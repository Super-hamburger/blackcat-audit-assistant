"""Pick single-piece labels out of Yamato PDFs, per customer, in shelf order.

文件粘贴 prints LP[shelf/customer] on single-piece labels only, so a page without
that marker is a multi-piece order and is skipped.
"""
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import unicodedata

import fitz

from modules.label_printing.calibration import LabelPrintAdjustment, is_identity_adjustment
from modules.label_printing.processor import (
    LabelPrintingError, detect_label_type, extract_label_id, parse_pdf_label_marker,
)

KINDS = ("宅急便", "投函")
# 7.9 mm to the left: the -30 px that the 共创 website uses when it prints labels.
DEFAULT_POSITION = LabelPrintAdjustment(offset_x_tenth_mm=-79)
POINTS_PER_MM = 72 / 25.4


class SortError(Exception):
    """A problem explained for the user."""


@dataclass(frozen=True)
class Label:
    source: int  # index in Batch.files
    page: int
    customer: str
    shelf: str
    kind: str
    number: str  # tracking number


@dataclass
class Batch:
    files: list  # [(path, pages)]
    groups: dict = field(default_factory=dict)  # customer -> labels in shelf order
    skipped: int = 0  # multi-piece labels
    warnings: list = field(default_factory=list)

    @property
    def count(self):
        return sum(len(labels) for labels in self.groups.values())


def shelf_key(shelf):
    """Natural order, part by part: 2-1 < 9-8 < 10-1 < 10-1-2 < A-2 < A-10."""
    parts = re.findall(r"\d+|[^\W\d_]+", unicodedata.normalize("NFKC", shelf).upper())
    return tuple((0, int(part), "") if part.isdecimal() else (1, 0, part) for part in parts)


def _order(label):
    return shelf_key(label.shelf), KINDS.index(label.kind), label.source, label.page


def _open(path):
    try:
        document = fitz.open(path)
    except Exception as error:
        raise SortError(f"{Path(path).name} 打不开，文件可能已损坏") from error
    if document.needs_pass or not document.is_pdf:
        document.close()
        raise SortError(f"{Path(path).name} 不是可以读取的 PDF")
    return document


def _places(places):
    shown = "、".join(places[:3])
    return shown + (f" 等 {len(places)} 张" if len(places) > 3 else "")


def read_labels(paths):
    unique = list({os.path.normcase(os.path.abspath(path)): str(path) for path in paths}.values())
    batch = Batch([])
    labels, numbers, contents = [], set(), {}
    repeated, unmarked, twins = [], [], []
    for source, path in enumerate(unique):
        with _open(path) as document:
            batch.files.append((path, document.page_count))
            for page in document:
                text, place = page.get_text(), f"{Path(path).name} 第 {page.number + 1} 页"
                if not text.strip():
                    raise SortError(f"{place}读不出文字，请用黑猫网站下载的原始 PDF")
                try:
                    marker = parse_pdf_label_marker(text, page.number + 1)
                except LabelPrintingError as error:
                    raise SortError(f"{place}的货架标记不完整，没有生成") from error
                if marker is None:
                    if "*1" in (line.strip() for line in text.splitlines()):
                        unmarked.append(place)
                    else:
                        batch.skipped += 1
                    continue
                shelf, customer = marker
                number = extract_label_id(text)
                if not number:
                    raise SortError(f"{place}找不到黑猫单号")
                if number in numbers:
                    repeated.append(place)
                    continue
                numbers.add(number)
                content = re.sub(rf"a?{'-?'.join(re.findall('....', number))}a?", "", text)
                if content in contents:
                    twins.append(f"{contents[content]} 和 {place}")
                contents.setdefault(content, place)
                labels.append(Label(source, page.number, customer, shelf, detect_label_type(text), number))
    for label in sorted(labels, key=_order):
        batch.groups.setdefault(label.customer, []).append(label)
    batch.groups = dict(sorted(batch.groups.items(), key=lambda item: int(item[0])))
    if twins:
        batch.warnings.append(f"同一单可能出了两个单号，请核对：{_places(twins)}")
    if unmarked:
        batch.warnings.append(f"有单件订单没印货架，没有放进来：{_places(unmarked)}")
    if repeated:
        batch.warnings.append(f"重复的面单只保留一张：{_places(repeated)}")
    return batch


def _content_box(page):
    """Visible area that carries ink, ignoring a background that fills the page.

    Yamato labels also hold text placed outside the page, which never prints.
    """
    box = fitz.EMPTY_RECT()
    for kind, area in page.get_bboxlog():
        visible = fitz.Rect(area) & page.rect
        if visible.is_empty or "ignore" in kind or "clip" in kind or visible.width > page.rect.width * .97:
            continue
        box |= visible
    return box


def _move(document, page, position, kind):
    """Shift and scale the page content; the page size stays the same."""
    if page.rotation:
        raise SortError(f"{kind}面单的页面是旋转过的，没法调整位置")
    scale = position.scale_tenth_percent / 1000
    dx = position.offset_x_tenth_mm / 10 * POINTS_PER_MM
    dy = position.offset_y_tenth_mm / 10 * POINTS_PER_MM
    width, height = page.rect.width, page.rect.height
    box = _content_box(page) * fitz.Matrix(scale, 0, 0, scale, width / 2 * (1 - scale) + dx, height / 2 * (1 - scale) + dy)
    if box.x0 < -.5 or box.y0 < -.5 or box.x1 > width + .5 or box.y1 > height + .5:
        raise SortError(f"{kind}的位置调得太多，内容会超出纸边，没有生成")
    frame = page.mediabox
    x = (frame.x0 + frame.x1) / 2 * (1 - scale) + dx
    y = (frame.y0 + frame.y1) / 2 * (1 - scale) - dy  # PDF counts upwards
    page.wrap_contents()
    streams = []
    for data in (f"q {scale:g} 0 0 {scale:g} {x:.4f} {y:.4f} cm\n", "\nQ\n"):
        xref = document.get_new_xref()
        document.update_object(xref, "<<>>")
        document.update_stream(xref, data.encode())
        streams.append(xref)
    order = [streams[0], *page.get_contents(), streams[1]]
    document.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{xref} 0 R" for xref in order) + "]")


def _write(batch, labels, path, positions):
    """Write the labels in the given order and read the file back to prove it."""
    temporary = path.with_name(f".{path.stem}.{os.getpid()}.tmp.pdf")
    try:
        with fitz.open() as output:
            starts = {}
            for source in sorted({label.source for label in labels}):
                starts[source] = output.page_count
                with _open(batch.files[source][0]) as document:
                    output.insert_pdf(document)
            pages = [starts[label.source] + label.page for label in labels]
            if max(pages) >= output.page_count:
                raise SortError("面单文件刚刚被改过，请重新放入")
            output.select(pages)
            for index, label in enumerate(labels):
                position = positions.get(label.kind)
                if position and not is_identity_adjustment(position):
                    _move(output, output[index], position, label.kind)
            output.save(temporary, garbage=3, deflate=True)
        with fitz.open(temporary) as written:
            texts = [page.get_text() for page in written]
        actual = [(parse_pdf_label_marker(text, 1), extract_label_id(text)) for text in texts]
        if actual != [((label.shelf, label.customer), label.number) for label in labels]:
            raise SortError("面单文件刚刚被改过，请重新放入")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_group(batch, customer, split, folder, replaces=(), positions=None):
    """Create the PDFs of one customer; replaces are this group's earlier files.

    positions maps a label type to its LabelPrintAdjustment; None leaves labels as they are.
    """
    labels = batch.groups[customer]
    kinds = [kind for kind in KINDS if any(label.kind == kind for label in labels)]
    parts = [[kind] for kind in kinds] if split else [kinds]
    folder, created = Path(folder), []
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for old in replaces:  # a leftover file could be printed a second time
            old.unlink(missing_ok=True)
        for part in parts:
            chosen = [label for label in labels if label.kind in part]
            path = folder / f"{customer}_{'和'.join(part)}_{len(chosen)}张.pdf"
            _write(batch, chosen, path, positions or {})
            created.append(path)
    except PermissionError as error:
        name = Path(error.filename).name if error.filename else "PDF"
        raise SortError(f"{name} 正在使用，请先关闭它再生成") from error
    except OSError as error:
        raise SortError(f"保存不了，请检查文件夹能不能写入：{folder}") from error
    return created
