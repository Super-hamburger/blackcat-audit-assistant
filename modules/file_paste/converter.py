from copy import copy
from datetime import datetime
import os
from pathlib import Path
import re
import sys
import threading
import time
import unicodedata

from openpyxl.styles import PatternFill

from core.file_safe import ensure_writable_dir
from modules.file_paste.address_splitter import split_japanese_address
from modules.file_paste.template import load_upload_template


ONE_PIECE_HEADERS = [
    "参考单号", "SKU", "收件人", "收件电话", "州", "城市", "地址", "收件邮编",
]

ONE_PIECE_REQUIRED_HEADERS = ONE_PIECE_HEADERS + [
    "数量", "货架", "运输方式", "客户编号",
]

NEW_BLACKCAT_HEADERS = [
    "单号", "收件人电话", "收件邮编", "收件地址", "详细地址",
    "收件姓名", "sku", "明细",
]

YAMATO_SENDER_HEADERS = [
    "お客様管理番号(内部ID)",
    "お届け先電話番号",
    "お届け先郵便番号",
    "お届け先名",
    "ご依頼主電話番号",
]

WORKBOOK_ROLE_ONE_PIECE = "one_piece"
WORKBOOK_ROLE_YAMATO_SENDER = "yamato_sender"
WORKBOOK_ROLE_NEW_BLACKCAT = "new_blackcat"
WORKBOOK_ROLE_LABELS = {
    WORKBOOK_ROLE_ONE_PIECE: "一件代发表",
    WORKBOOK_ROLE_YAMATO_SENDER: "黑猫客服号码辅助表",
    WORKBOOK_ROLE_NEW_BLACKCAT: "黑猫新版表",
}

MARK_ADDRESS_SPLIT = PatternFill("solid", fgColor="FFF2CC")
MARK_ADDRESS_OVERFLOW = PatternFill("solid", fgColor="F4CCCC")
MARK_QUANTITY_ISSUE = PatternFill("solid", fgColor="F4CCCC")
MARK_MISSING_REQUIRED = PatternFill("solid", fgColor="F4CCCC")
MARK_SHIPMENT_TYPE_ISSUE = PatternFill("solid", fgColor="F4CCCC")

TEXT_COLUMNS = ("A", "B", "I", "K", "L", "M", "N", "O", "P", "T", "AB", "AC", "AD")
PROGRESS_REPORT_INTERVAL = 50
MAX_OUTPUT_ROWS = 999
MARKER_MAX_LENGTH = 50
B2_PHONE_MAX_DIGITS = 15


class ConversionCancelled(Exception):
    """Raised when the user ends an in-progress file conversion."""


class ConversionError(Exception):
    """Raised when an upload record cannot be converted safely."""


class OrderSetMismatchError(ConversionError):
    """Raised when the two one-piece source files do not contain the same orders."""

    def __init__(self, message, primary_only, sender_only, primary_count, sender_count):
        super().__init__(message)
        self.primary_only = list(primary_only)
        self.sender_only = list(sender_only)
        self.primary_count = primary_count
        self.sender_count = sender_count


class ConversionControl:
    """Thread-safe pause and cancellation control shared by UI and converter."""

    def __init__(self):
        self._paused = threading.Event()
        self._cancelled = threading.Event()

    @property
    def paused(self):
        return self._paused.is_set()

    @property
    def cancelled(self):
        return self._cancelled.is_set()

    def pause(self):
        self._paused.set()

    def resume(self):
        self._paused.clear()

    def cancel(self):
        self._cancelled.set()
        self._paused.clear()

    def checkpoint(self):
        while self._paused.is_set():
            if self._cancelled.wait(0.03):
                raise ConversionCancelled()
        if self._cancelled.is_set():
            raise ConversionCancelled()


def report_progress(callback, phase, message, current=None, total=None, indeterminate=False):
    if not callback:
        return
    callback({
        "phase": phase,
        "message": message,
        "current": current,
        "total": total,
        "indeterminate": indeterminate,
    })


def should_report_progress(current, total):
    return current == 1 or current == total or current % PROGRESS_REPORT_INTERVAL == 0


def norm(value):
    if value is None:
        return ""
    return str(value).strip()


def normalized_header(value):
    return norm(value).replace("\n", "").replace("\r", "").replace(" ", "")


def build_header_map(ws):
    result = {}
    for cell in ws[1]:
        key = normalized_header(cell.value)
        if key:
            result[key] = cell.column
    return result


def count_duplicate_required_headers(ws, names):
    required = {normalized_header(name) for name in names}
    counts = {}
    for cell in ws[1]:
        key = normalized_header(cell.value)
        if key in required:
            counts[key] = counts.get(key, 0) + 1
    return sum(count > 1 for count in counts.values())


def has_headers(header_map, names):
    return all(normalized_header(name) in header_map for name in names)


def detect_workbook_role(path):
    from openpyxl import load_workbook

    path = Path(path)
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        raise ConversionError(f"不支持的 Excel 文件类型：{path.name}。")
    try:
        path = path.resolve(strict=True)
    except OSError as error:
        raise ConversionError(f"Excel 文件不存在：{path.name}。") from error
    if not path.is_file():
        raise ConversionError(f"Excel 路径不是文件：{path.name}。")
    workbook = None
    try:
        workbook = load_workbook(path, data_only=True, read_only=True)
        header_map = build_header_map(workbook.worksheets[0])
        duplicate_counts = {
            WORKBOOK_ROLE_ONE_PIECE: count_duplicate_required_headers(
                workbook.worksheets[0], ONE_PIECE_REQUIRED_HEADERS
            ),
            WORKBOOK_ROLE_YAMATO_SENDER: count_duplicate_required_headers(
                workbook.worksheets[0], YAMATO_SENDER_HEADERS
            ),
            WORKBOOK_ROLE_NEW_BLACKCAT: count_duplicate_required_headers(
                workbook.worksheets[0], NEW_BLACKCAT_HEADERS
            ),
        }
    except Exception as error:
        raise ConversionError(
            f"无法读取或识别 Excel：{path.name}。请确认文件存在、未损坏且未加密。"
        ) from error
    finally:
        if workbook:
            try:
                workbook.close()
            except Exception:
                pass

    matched_roles = []
    if has_headers(header_map, ONE_PIECE_REQUIRED_HEADERS):
        matched_roles.append(WORKBOOK_ROLE_ONE_PIECE)
    if has_headers(header_map, YAMATO_SENDER_HEADERS):
        matched_roles.append(WORKBOOK_ROLE_YAMATO_SENDER)
    if has_headers(header_map, NEW_BLACKCAT_HEADERS):
        matched_roles.append(WORKBOOK_ROLE_NEW_BLACKCAT)
    if not matched_roles:
        raise ConversionError(
            f"无法识别 Excel 类型：{path.name}。请选择一件代发表、黑猫辅助表或黑猫新版表。"
        )
    if len(matched_roles) > 1:
        raise ConversionError(
            f"Excel 表头同时符合多种类型：{path.name}。请检查表头后重试。"
        )
    role = matched_roles[0]
    if duplicate_counts[role]:
        raise ConversionError(
            f"{WORKBOOK_ROLE_LABELS[role]}有 {duplicate_counts[role]} 个必需表头重复："
            f"{path.name}。已停止生成。"
        )
    return role


def resolve_file_paste_sources(source_paths):
    if isinstance(source_paths, (str, Path)):
        source_paths = [source_paths]
    paths = [Path(path) for path in (source_paths or []) if norm(path)]
    if not paths:
        raise ConversionError("请至少选择一份 Excel。")
    if len(paths) > 2:
        raise ConversionError("一次最多选择两份 Excel。")

    try:
        paths = [path.resolve(strict=True) for path in paths]
    except OSError as error:
        raise ConversionError("所选 Excel 中有文件不存在或无法访问。") from error
    resolved_keys = [os.path.normcase(str(path)) for path in paths]
    if len(set(resolved_keys)) != len(resolved_keys):
        raise ConversionError("不能重复选择同一份 Excel。")
    if len(paths) == 2 and os.path.samefile(paths[0], paths[1]):
        raise ConversionError("不能重复选择同一份 Excel。")

    detected = [(path, detect_workbook_role(path)) for path in paths]
    if len(detected) == 1:
        path, role = detected[0]
        if role == WORKBOOK_ROLE_NEW_BLACKCAT:
            return {
                "source_path": str(path),
                "sender_source_path": None,
                "source_type": "黑猫新版表格",
            }
        if role == WORKBOOK_ROLE_ONE_PIECE:
            raise ConversionError("一件代发表还需要同时选择对应的黑猫客服号码辅助表。")
        raise ConversionError("黑猫客服号码辅助表不能单独生成，请同时选择一件代发表。")

    role_to_path = {role: path for path, role in detected}
    expected_roles = {WORKBOOK_ROLE_ONE_PIECE, WORKBOOK_ROLE_YAMATO_SENDER}
    if set(role_to_path) == expected_roles and len(role_to_path) == 2:
        return {
            "source_path": str(role_to_path[WORKBOOK_ROLE_ONE_PIECE]),
            "sender_source_path": str(role_to_path[WORKBOOK_ROLE_YAMATO_SENDER]),
            "source_type": "一件代发表格",
        }

    labels = [WORKBOOK_ROLE_LABELS[role] for _, role in detected]
    raise ConversionError(
        "所选 Excel 组合不正确：" + "、".join(labels)
        + "。两份文件必须分别是一件代发表和黑猫客服号码辅助表；"
        "黑猫新版表请单独选择。"
    )


def read(row, header_map, name):
    index = header_map.get(normalized_header(name))
    return "" if index is None else norm(row[index - 1].value)


def read_raw(row, header_map, name):
    index = header_map.get(normalized_header(name))
    return None if index is None else row[index - 1].value


def canonical_reference(value):
    return unicodedata.normalize("NFKC", norm(value))


def canonical_phone(value):
    # B2 accepts up to 15 half-width digits/hyphens; write the digit-only form.
    text = unicodedata.normalize("NFKC", norm(value))
    compact = re.sub(r"[\s\-‐‑‒–—―ー−()（）]", "", text)
    if not compact.isascii() or not compact.isdigit():
        return ""
    if len(compact) > B2_PHONE_MAX_DIGITS:
        return ""
    return compact


def phone_validation_issue(value, is_text):
    if not norm(value):
        return "为空"
    if not is_text:
        return "不是文本"
    if not canonical_phone(value):
        return "格式不正确"
    return ""


def canonical_postal(value):
    text = unicodedata.normalize("NFKC", norm(value))
    compact = re.sub(r"[\s\-]", "", text)
    if not compact.isascii() or not compact.isdigit() or len(compact) != 7:
        return ""
    return compact


def canonical_recipient(value):
    text = unicodedata.normalize("NFKC", norm(value))
    return re.sub(r"\s+", "", text)


def recipient_names_match(primary_value, sender_value):
    primary = norm(primary_value)
    sender = norm(sender_value)
    primary_name = canonical_recipient(primary)
    sender_name = canonical_recipient(sender)
    if not primary_name or not sender_name:
        return False
    if primary_name == sender_name:
        return True

    # Some sender exports cap names at 16 full-width / 32 half-width units.
    # Only accept the exact maximal CP932 prefix; retain the full source name.
    capacity = 32
    try:
        if len(primary.encode("cp932")) <= capacity or len(sender.encode("cp932")) > capacity:
            return False
    except UnicodeEncodeError:
        return False
    used = 0
    prefix = []
    for character in primary:
        width = len(character.encode("cp932"))
        if used + width > capacity:
            break
        prefix.append(character)
        used += width
    # Normalization must not change a split half-width voiced kana's identity.
    return sender == "".join(prefix) and primary_name.startswith(sender_name)


def row_has_data(row):
    return any(norm(cell.value) for cell in row)


def build_unique_reference_index(records, label):
    index = {}
    duplicate_count = 0
    for record in records:
        key = canonical_reference(record["reference"])
        if key in index:
            duplicate_count += 1
        else:
            index[key] = record
    if duplicate_count:
        raise ConversionError(f"{label}有 {duplicate_count} 个重复订单键，已停止生成。")
    return index


def unmatched_reference_records(records, other_records):
    available = {}
    for record in other_records:
        key = canonical_reference(record["reference"])
        available[key] = available.get(key, 0) + 1
    unmatched = []
    for record in records:
        key = canonical_reference(record["reference"])
        if available.get(key, 0):
            available[key] -= 1
        else:
            unmatched.append(record)
    return unmatched


def read_yamato_sender_records(sheet, control, progress_callback=None):
    duplicate_header_count = count_duplicate_required_headers(
        sheet,
        YAMATO_SENDER_HEADERS,
    )
    if duplicate_header_count:
        raise ConversionError(
            f"客服号码辅助 Excel 有 {duplicate_header_count} 个必需表头重复，已停止生成。"
        )
    header_map = build_header_map(sheet)
    if not has_headers(header_map, YAMATO_SENDER_HEADERS):
        raise ConversionError(
            "客服号码辅助 Excel 格式不正确，需要包含内部ID、收件电话、"
            "收件邮编、收件人名和客服号码列。"
        )

    total = max(0, (sheet.max_row or 1) - 1)
    report_progress(
        progress_callback,
        "reading_sender",
        f"正在读取客服号码辅助表（0/{total}）",
        0,
        total,
    )
    records = []
    missing_reference_rows = 0
    for source_index, row in enumerate(sheet.iter_rows(min_row=2), start=1):
        control.checkpoint()
        if row_has_data(row):
            reference_raw = read_raw(row, header_map, "お客様管理番号(内部ID)")
            reference = norm(reference_raw)
            if not canonical_reference(reference):
                missing_reference_rows += 1
            else:
                delivery_phone_raw = read_raw(row, header_map, "お届け先電話番号")
                requester_phone_raw = read_raw(row, header_map, "ご依頼主電話番号")
                records.append({
                    "reference": reference,
                    "reference_is_text": isinstance(reference_raw, str),
                    "source_row": source_index + 1,
                    "delivery_phone": norm(delivery_phone_raw),
                    "delivery_phone_is_text": isinstance(delivery_phone_raw, str),
                    "postal": read(row, header_map, "お届け先郵便番号"),
                    "recipient": read(row, header_map, "お届け先名"),
                    "requester_phone": norm(requester_phone_raw),
                    "requester_phone_is_text": isinstance(requester_phone_raw, str),
                })
        if should_report_progress(source_index, total):
            report_progress(
                progress_callback,
                "reading_sender",
                f"正在读取客服号码辅助表（{source_index}/{total}）",
                source_index,
                total,
            )

    if missing_reference_rows:
        raise ConversionError(
            f"客服号码辅助表有 {missing_reference_rows} 行缺少内部ID，已停止生成。"
        )
    return records


def merge_requester_phones(records, sender_records):
    primary_non_text_keys = sum(
        not record.get("reference_is_text", True) for record in records
    )
    sender_non_text_keys = sum(
        not record.get("reference_is_text", True) for record in sender_records
    )
    if primary_non_text_keys or sender_non_text_keys:
        raise ConversionError(
            "订单键必须按文本保存以避免前导零或长数字失真："
            f"主表 {primary_non_text_keys} 行，辅助表 {sender_non_text_keys} 行。已停止生成。"
        )
    primary_only = unmatched_reference_records(records, sender_records)
    sender_only = unmatched_reference_records(sender_records, records)
    if primary_only or sender_only:
        raise OrderSetMismatchError(
            "两份 Excel 的订单无法完全对应："
            f"一件代发表 {len(records)} 条，黑猫辅助表 {len(sender_records)} 条；"
            f"一件代发表未匹配 {len(primary_only)} 条，"
            f"黑猫辅助表未匹配 {len(sender_only)} 条。"
            "已停止生成上传表。",
            primary_only,
            sender_only,
            len(records),
            len(sender_records),
        )

    primary_index = build_unique_reference_index(records, "一件代发表")
    sender_index = build_unique_reference_index(sender_records, "客服号码辅助表")

    invalid_requester = set()
    invalid_recipient = {issue: set() for issue in ("为空", "不是文本", "格式不正确")}
    invalid_postal = {issue: set() for issue in ("为空", "格式不正确")}
    missing_recipient = set()
    phone_mismatch = set()
    postal_mismatch = set()
    recipient_mismatch = set()
    field_details = []
    field_detail_count = 0

    def add_field_detail(detail):
        nonlocal field_detail_count
        field_detail_count += 1
        if len(field_details) < 8:
            field_details.append(detail)

    for key, record in primary_index.items():
        sender = sender_index[key]
        primary_location = f"主表第 {record.get('source_row', '?')} 行（收件电话）"
        sender_location = f"辅助表第 {sender.get('source_row', '?')} 行（お届け先電話番号）"
        requester_issue = phone_validation_issue(
            sender["requester_phone"], sender["requester_phone_is_text"],
        )
        if requester_issue:
            invalid_requester.add(key)
            add_field_detail(
                f"辅助表第 {sender.get('source_row', '?')} 行（ご依頼主電話番号）：{requester_issue}"
            )
        primary_issue = phone_validation_issue(record["phone"], record.get("phone_is_text", True))
        sender_issue = phone_validation_issue(
            sender["delivery_phone"], sender.get("delivery_phone_is_text", True),
        )
        for issue, location in ((primary_issue, primary_location), (sender_issue, sender_location)):
            if issue:
                invalid_recipient[issue].add(key)
                add_field_detail(f"{location}：{issue}")
        primary_postal = canonical_postal(record["postal"])
        sender_postal = canonical_postal(sender["postal"])
        if (
            not primary_issue
            and not sender_issue
            and canonical_phone(record["phone"]) != canonical_phone(sender["delivery_phone"])
        ):
            phone_mismatch.add(key)
            add_field_detail(f"{primary_location} 与 {sender_location}：收件电话不一致")
        primary_postal_location = f"主表第 {record.get('source_row', '?')} 行（收件邮编）"
        sender_postal_location = f"辅助表第 {sender.get('source_row', '?')} 行（お届け先郵便番号）"
        for value, postal, location in (
            (record["postal"], primary_postal, primary_postal_location),
            (sender["postal"], sender_postal, sender_postal_location),
        ):
            if not postal:
                issue = "为空" if not norm(value) else "格式不正确"
                invalid_postal[issue].add(key)
                add_field_detail(f"{location}：{issue}")
        if primary_postal and sender_postal and primary_postal != sender_postal:
            postal_mismatch.add(key)
            add_field_detail(f"{primary_postal_location} 与 {sender_postal_location}：收件邮编不一致")
        primary_name = canonical_recipient(record["recipient"])
        sender_name = canonical_recipient(sender["recipient"])
        primary_name_location = f"主表第 {record.get('source_row', '?')} 行（收件人）"
        sender_name_location = f"辅助表第 {sender.get('source_row', '?')} 行（お届け先名）"
        for name, location in ((primary_name, primary_name_location), (sender_name, sender_name_location)):
            if not name:
                missing_recipient.add(key)
                add_field_detail(f"{location}：为空")
        if primary_name and sender_name and not recipient_names_match(record["recipient"], sender["recipient"]):
            recipient_mismatch.add(key)
            add_field_detail(f"{primary_name_location} 与 {sender_name_location}：收件人名不一致")

    problems = []
    if invalid_requester:
        problems.append(f"客服号码为空、不是文本或格式不正确 {len(invalid_requester)} 单")
    for issue, references in invalid_recipient.items():
        if references:
            problems.append(f"收件电话{issue} {len(references)} 单")
    if phone_mismatch:
        problems.append(f"收件电话不一致 {len(phone_mismatch)} 单")
    for issue, references in invalid_postal.items():
        if references:
            problems.append(f"收件邮编{issue} {len(references)} 单")
    if postal_mismatch:
        problems.append(f"收件邮编不一致 {len(postal_mismatch)} 单")
    if missing_recipient:
        problems.append(f"收件人名为空 {len(missing_recipient)} 单")
    if recipient_mismatch:
        problems.append(f"收件人名不一致 {len(recipient_mismatch)} 单")
    if problems:
        message = "客服号码辅助表校验失败：" + "；".join(problems) + "。已停止生成。"
        if invalid_requester or any(invalid_recipient.values()):
            message += "\n请核对原始号码并按文本保存；电话规范化后须为最多 15 位半角数字，不补零或删减数字。"
        if any(invalid_postal.values()):
            message += "\n邮编按现有规则需为 7 位数字，请核对原始邮编，不要直接补零。"
        if field_details:
            message += "\n字段问题定位：\n" + "\n".join(field_details)
            if field_detail_count > len(field_details):
                message += f"\n另有 {field_detail_count - len(field_details)} 处字段问题未展示，请核对两份原表后重试。"
        raise ConversionError(message)

    for key, record in primary_index.items():
        record["requester_phone"] = sender_index[key]["requester_phone"]
    return len(primary_index)


def create_mismatch_report_path(output_dir):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = Path(output_dir) / f"数据不一致明细_{timestamp}.xlsx"
    suffix = 2
    while candidate.exists():
        candidate = Path(output_dir) / f"数据不一致明细_{timestamp}_{suffix}.xlsx"
        suffix += 1
    return candidate


def write_order_mismatch_report(
    mismatch,
    output_dir,
    source_path,
    sender_source_path,
):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    report_path = create_mismatch_report_path(output_dir)
    temp_path = report_path.with_name(
        f".{report_path.stem}.{os.getpid()}.tmp.xlsx"
    )
    workbook = Workbook()
    try:
        summary = workbook.active
        summary.title = "对比说明"
        summary.append(["项目", "内容"])
        summary_rows = [
            ("结果", "两份 Excel 的订单集合不一致，已停止生成上传表。"),
            ("生成时间", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            ("一件代发表", Path(source_path).name),
            ("黑猫辅助表", Path(sender_source_path).name),
            ("一件代发表数据量", str(mismatch.primary_count)),
            ("黑猫辅助表数据量", str(mismatch.sender_count)),
            ("一件代发表未匹配", str(len(mismatch.primary_only))),
            ("黑猫辅助表未匹配", str(len(mismatch.sender_only))),
        ]
        for row in summary_rows:
            summary.append(row)
        summary.freeze_panes = "A2"
        summary.auto_filter.ref = summary.dimensions
        summary.column_dimensions["A"].width = 24
        summary.column_dimensions["B"].width = 72

        primary_sheet = workbook.create_sheet("一件代发表未匹配")
        primary_headers = [
            "原表行号",
            "参考单号",
            "收件人",
            "收件电话",
            "收件邮编",
            "SKU",
            "数量",
            "货架",
            "客户编号",
            "州",
            "城市",
            "地址",
            "地址2",
            "运输方式",
        ]
        primary_sheet.append(primary_headers)
        for record in mismatch.primary_only:
            primary_sheet.append([
                record.get("source_row", ""),
                record.get("reference", ""),
                record.get("recipient", ""),
                record.get("phone", ""),
                record.get("postal", ""),
                record.get("sku", ""),
                record.get("quantity", ""),
                record.get("shelf", ""),
                record.get("customer_id", ""),
                record.get("prefecture", ""),
                record.get("city", ""),
                record.get("street", ""),
                record.get("apartment", ""),
                record.get("shipping_method", ""),
            ])

        sender_sheet = workbook.create_sheet("黑猫辅助表未匹配")
        sender_headers = [
            "原表行号",
            "内部ID",
            "收件人名",
            "收件电话",
            "收件邮编",
            "客服号码",
        ]
        sender_sheet.append(sender_headers)
        for record in mismatch.sender_only:
            sender_sheet.append([
                record.get("source_row", ""),
                record.get("reference", ""),
                record.get("recipient", ""),
                record.get("delivery_phone", ""),
                record.get("postal", ""),
                record.get("requester_phone", ""),
            ])

        for sheet in workbook.worksheets:
            for cell in sheet[1]:
                cell.font = Font(bold=True)
            if sheet is summary:
                for row in sheet.iter_rows(min_row=2):
                    for cell in row:
                        if cell.value is not None:
                            cell.value = norm(cell.value)
                            cell.data_type = "s"
                            cell.number_format = "@"
                continue
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for column in range(2, sheet.max_column + 1):
                for row in range(2, sheet.max_row + 1):
                    cell = sheet.cell(row, column)
                    if cell.value is not None:
                        cell.value = norm(cell.value)
                        cell.data_type = "s"
                    cell.number_format = "@"
            for column_cells in sheet.columns:
                max_length = max(
                    (len(norm(cell.value)) for cell in column_cells),
                    default=0,
                )
                sheet.column_dimensions[column_cells[0].column_letter].width = min(
                    max(max_length + 2, 12),
                    42,
                )

        workbook.save(temp_path)
        os.replace(temp_path, report_path)
    except Exception:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass
        raise
    finally:
        workbook.close()
    return report_path


def split_skus(value):
    return [part.strip() for part in re.split(r"[,，]", norm(value)) if part.strip()]


def make_pdf_label_marker(shelf, customer_id, reference):
    shelf, customer_id = str(shelf or "").strip(), str(customer_id or "").strip()
    invalid_component = (
        not shelf
        or not customer_id
        or any(ch in f"{shelf}{customer_id}" for ch in "[]/")
    )
    if invalid_component:
        raise ConversionError(f"参考单号 {reference} 的货架或客户编号不能生成 LP 标记")
    marker = f"LP[{shelf}/{customer_id}]"
    if len(marker) > MARKER_MAX_LENGTH:
        raise ConversionError(f"参考单号 {reference} 的 LP 标记超过50字符")
    return marker


def is_strict_single_sku(record):
    item_text, quantity_issue = resolve_sku_quantities(
        record["sku"], record.get("quantity", "")
    )
    return (
        len(split_skus(record["sku"])) == 1
        and quantity_issue is None
        and item_text.endswith("*1")
    )


def split_records_by_sku_kind(records):
    sku_one_records = []
    sku_many_or_multi_records = []
    for record in records:
        target = sku_one_records if is_strict_single_sku(record) else sku_many_or_multi_records
        target.append(record)
    return sku_one_records, sku_many_or_multi_records, list(records)


def chunk_records(records, size=None):
    size = size or MAX_OUTPUT_ROWS
    return [records[index:index + size] for index in range(0, len(records), size)]


def resolve_sku_quantities(sku_text, quantity_value):
    skus = split_skus(sku_text)
    if not skus:
        return "", "SKU为空"

    quantity_text = unicodedata.normalize("NFKC", norm(quantity_value))
    explicit = re.fullmatch(r"\*(\d+)(?:\+\*(\d+))*", quantity_text)
    if explicit:
        amounts = [int(amount) for amount in re.findall(r"\*(\d+)", quantity_text)]
        if len(amounts) == len(skus):
            return ",".join(f"{sku}*{amount}" for sku, amount in zip(skus, amounts)), None
        return "", "SKU数量与数量明细项数不一致"

    if re.fullmatch(r"\d+", quantity_text):
        total = int(quantity_text)
        if len(skus) == 1:
            return f"{skus[0]}*{total}", None
        if total == len(skus):
            return ",".join(f"{sku}*1" for sku in skus), None
        return "", "多个SKU只有总数量，无法确认每个SKU数量"

    return "", "数量格式无法识别"


def split_item_text_for_ad(item_text, limit=50):
    items = split_skus(item_text)
    ad_items = []

    for index, item in enumerate(items):
        candidate = ",".join([*ad_items, item])
        if len(candidate) <= limit:
            ad_items.append(item)
            continue
        return ",".join(ad_items), ",".join(items[index:])

    return ",".join(ad_items), ""


def resolve_shipment_type(value):
    text = norm(value)
    has_toukan = "投函" in text
    has_takkyubin = "宅急便" in text
    if has_toukan == has_takkyubin:
        return "", "发货方式无法唯一识别"
    return ("A", None) if has_toukan else ("0", None)


def sku_quantity_group_key(sku_text, quantity_value):
    skus = split_skus(sku_text)
    if not skus:
        return 3

    item_text, quantity_issue = resolve_sku_quantities(sku_text, quantity_value)
    if quantity_issue:
        return 3

    if len(skus) > 1:
        return 2

    amount = int(item_text.rsplit("*", 1)[1])
    return 0 if amount == 1 else 1


def shelf_sort_key(value, source_index):
    shelf = norm(value)
    if not shelf or len(split_skus(shelf)) != 1:
        return 2, source_index

    parts = re.split(r"[-－]", shelf)
    if all(re.fullmatch(r"[0-9０-９]+", part) for part in parts):
        return 0, tuple(int(unicodedata.normalize("NFKC", part)) for part in parts), source_index
    if re.match(r"^[A-Za-z]", shelf):
        return 1, shelf.casefold(), source_index
    return 2, source_index


def combine_blackcat_address(record):
    parts = [record["address"], record["detail_address"]]
    return " ".join(part for part in parts if part)


def combine_one_piece_address(record):
    main = "".join(record[key] for key in ("prefecture", "city", "street") if record[key])
    return " ".join(part for part in (main, record["apartment"]) if part)


def clone_template_row(sheet, source_row, target_row, template_styles=None):
    for source in sheet[source_row]:
        if source.value is None and not source.has_style:
            continue
        column = source.column
        target = sheet.cell(target_row, column)
        target.value = source.value
        if source.has_style:
            target._style = copy(
                source._style if template_styles is None else template_styles[column]
            )


def set_text(sheet, coordinate, value):
    cell = sheet[coordinate]
    if value is None:
        cell.value = None
    else:
        cell.value = norm(value)
        cell.data_type = "s"
    cell.number_format = "@"


class UploadConverter:
    def convert(
        self,
        source_path,
        output_dir,
        open_after=True,
        progress_callback=None,
        control=None,
        *,
        sender_source_path=None,
    ):
        control = control or ConversionControl()
        control.checkpoint()
        report_progress(
            progress_callback,
            "identifying",
            "正在自动识别所选 Excel...",
            indeterminate=True,
        )
        selection = resolve_file_paste_sources([
            path for path in (source_path, sender_source_path) if path
        ])
        source_path = Path(selection["source_path"])
        sender_source_path = (
            Path(selection["sender_source_path"])
            if selection.get("sender_source_path")
            else None
        )
        output_dir = ensure_writable_dir(output_dir, "output")

        from openpyxl import load_workbook

        source_book = None
        sender_book = None
        batch_output_dir = None
        output_paths = []
        completed = False
        try:
            report_progress(progress_callback, "opening", "正在打开 Excel 文件...", indeterminate=True)
            source_book = load_workbook(source_path, data_only=True, read_only=True)
            control.checkpoint()
            source_sheet = source_book.worksheets[0]
            header_map = build_header_map(source_sheet)

            if has_headers(header_map, ONE_PIECE_REQUIRED_HEADERS):
                source_type = "一件代发表格"
                read_row = self.read_one_piece_row
            elif has_headers(header_map, NEW_BLACKCAT_HEADERS):
                source_type = "黑猫新版表格"
                read_row = self.read_new_blackcat_row
            else:
                raise ValueError("无法识别表格格式，需要黑猫新版表或一件代表。")

            if source_type == "一件代发表格":
                if not sender_source_path:
                    raise ConversionError(
                        "一件代发表必须同时选择对应的客服号码辅助 Excel。"
                    )
                if source_path.resolve() == sender_source_path.resolve():
                    raise ConversionError("主数据 Excel 和客服号码辅助 Excel 不能是同一个文件。")
            elif sender_source_path:
                raise ConversionError("黑猫新版表格不需要客服号码辅助 Excel，请清空第二个文件。")

            source_total = max(0, (source_sheet.max_row or 1) - 1)
            report_progress(
                progress_callback,
                "reading",
                f"正在读取数据（0/{source_total}）",
                0,
                source_total,
            )
            records = []
            missing_reference_rows = 0
            for source_index, row in enumerate(source_sheet.iter_rows(min_row=2), start=1):
                control.checkpoint()
                record = read_row(row, header_map)
                if record["reference"]:
                    record["source_index"] = source_index - 1
                    record["source_row"] = source_index + 1
                    records.append(record)
                elif row_has_data(row):
                    missing_reference_rows += 1
                if should_report_progress(source_index, source_total):
                    report_progress(
                        progress_callback,
                        "reading",
                        f"正在读取数据（{source_index}/{source_total}）",
                        source_index,
                        source_total,
                    )

            control.checkpoint()
            if missing_reference_rows and source_type == "一件代发表格":
                raise ConversionError(
                    f"源表有 {missing_reference_rows} 行缺少订单键，已停止生成。"
                )
            if not records and source_type != "一件代发表格":
                raise ValueError("源表中没有可生成的有效订单。")
            phone_merge_count = 0
            if source_type == "一件代发表格":
                report_progress(
                    progress_callback,
                    "opening_sender",
                    "正在打开客服号码辅助 Excel...",
                    indeterminate=True,
                )
                try:
                    sender_book = load_workbook(
                        sender_source_path,
                        data_only=True,
                        read_only=True,
                    )
                except Exception as error:
                    raise ConversionError(
                        "无法打开客服号码辅助 Excel，请确认文件存在、未损坏且未加密。"
                    ) from error
                control.checkpoint()
                sender_records = read_yamato_sender_records(
                    sender_book.worksheets[0],
                    control,
                    progress_callback,
                )
                if not records and not sender_records:
                    raise ValueError("源表中没有可生成的有效订单。")
                try:
                    phone_merge_count = merge_requester_phones(records, sender_records)
                except OrderSetMismatchError as mismatch:
                    report_progress(
                        progress_callback,
                        "exporting_mismatch",
                        "订单数量或单号不一致，正在导出差异明细...",
                        indeterminate=True,
                    )
                    try:
                        mismatch_report_path = write_order_mismatch_report(
                            mismatch,
                            output_dir,
                            source_path,
                            sender_source_path,
                        )
                    except Exception as report_error:
                        raise ConversionError(
                            f"{mismatch} 同时导出数据不一致明细失败：{report_error}"
                        ) from report_error
                    if open_after:
                        try:
                            os.startfile(mismatch_report_path.parent)
                        except OSError:
                            pass
                    raise ConversionError(
                        f"{mismatch} 数据不一致明细已导出：{mismatch_report_path}"
                    ) from mismatch
                report_progress(progress_callback, "sorting", "正在按货架排序...", indeterminate=True)
                records.sort(
                    key=lambda record: (
                        sku_quantity_group_key(record["sku"], record["quantity"]),
                        shelf_sort_key(record["shelf"], record["source_index"]),
                    )
                )

            total_records = len(records)
            report_progress(
                progress_callback,
                "writing",
                f"正在写入上传表（0/{total_records}）",
                0,
                total_records,
            )

            sku_one_records, sku_many_or_multi_records, complete_records = split_records_by_sku_kind(records)
            groups = [
                ("SKU×1", chunk) for chunk in chunk_records(sku_one_records)
            ] + [
                ("SKU×N和多SKU", chunk) for chunk in chunk_records(sku_many_or_multi_records)
            ] + [
                ("完整成品表", chunk) for chunk in chunk_records(complete_records)
            ]
            batch_output_dir = self.create_batch_output_dir(output_dir)
            split_count = 0
            overflow_count = 0
            missing_count = 0
            shipment_type_issue_count = 0
            quantity_issue_orders = []
            processed_records = 0
            part_numbers = {"SKU×1": 0, "SKU×N和多SKU": 0, "完整成品表": 0}

            for file_sequence, (label, chunk) in enumerate(groups, start=1):
                control.checkpoint()
                part_numbers[label] += 1
                track_metrics = label != "完整成品表"
                output_book, output_sheet = load_upload_template()
                try:
                    if output_sheet.max_row > 2:
                        output_sheet.delete_rows(3, output_sheet.max_row - 2)
                    stats = self.write_records_to_sheet(
                        output_sheet,
                        chunk,
                        source_type,
                        control,
                        progress_callback if track_metrics else None,
                        processed_records,
                        total_records,
                    )
                    if track_metrics:
                        split_count += stats["split_count"]
                        overflow_count += stats["overflow_count"]
                        missing_count += stats["missing_count"]
                        shipment_type_issue_count += stats["shipment_type_issue_count"]
                        quantity_issue_orders.extend(stats["quantity_issue_orders"])
                    output_path = batch_output_dir / self.output_file_name(
                        file_sequence,
                        label,
                        part_numbers[label],
                        len(chunk),
                    )
                    output_paths.append(output_path)
                    report_progress(
                        progress_callback,
                        "saving",
                        f"正在保存第 {file_sequence}/{len(groups)} 份上传表...",
                        indeterminate=True,
                    )
                    output_book.save(output_path)
                    control.checkpoint()
                    if track_metrics:
                        processed_records += len(chunk)
                finally:
                    output_book.close()

            report_progress(progress_callback, "completed", "上传表生成完成", len(records), len(records))
            output_opened = False
            output_open_warning = ""
            if open_after:
                try:
                    os.startfile(batch_output_dir)
                    output_opened = True
                except OSError:
                    output_open_warning = "文件已生成，但无法自动打开输出文件夹，请手动打开上述文件夹。"
            completed = True

            return {
                "output_path": str(output_paths[0]) if output_paths else str(batch_output_dir),
                "output_dir": str(batch_output_dir),
                "output_paths": [str(path) for path in output_paths],
                "file_count": len(output_paths),
                "row_count": len(records),
                "split_count": split_count,
                "missing_count": missing_count,
                "address_overflow_count": overflow_count,
                "quantity_issue_count": len(quantity_issue_orders),
                "shipment_type_issue_count": shipment_type_issue_count,
                "quantity_issue_orders": quantity_issue_orders,
                "source_type": source_type,
                "phone_merge_count": phone_merge_count,
                "output_opened": output_opened,
                "output_open_warning": output_open_warning,
            }
        finally:
            had_active_error = sys.exc_info()[0] is not None
            for workbook in (source_book, sender_book):
                if not workbook:
                    continue
                try:
                    workbook.close()
                except Exception:
                    pass
            if batch_output_dir and not completed:
                try:
                    self.cleanup_batch_output(batch_output_dir)
                except Exception:
                    if not had_active_error:
                        raise

    @staticmethod
    def output_file_name(sequence, label, part, count):
        return f"{sequence:02d}_{label}_第{part}份_{count}条.xlsx"

    @staticmethod
    def create_batch_output_dir(output_dir):
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        candidate = output_dir / f"黑猫上传表_{timestamp}"
        suffix = 2
        while candidate.exists():
            candidate = output_dir / f"黑猫上传表_{timestamp}_{suffix}"
            suffix += 1
        candidate.mkdir(parents=True)
        return candidate

    @staticmethod
    def cleanup_batch_output(batch_output_dir):
        first_error = None
        for path in batch_output_dir.iterdir():
            if path.is_file():
                try:
                    path.unlink()
                except OSError as error:
                    if first_error is None:
                        first_error = error
        try:
            batch_output_dir.rmdir()
        except OSError as error:
            if first_error is None:
                first_error = error
        if first_error is not None:
            raise first_error

    def write_records_to_sheet(
        self,
        output_sheet,
        records,
        source_type,
        control,
        progress_callback,
        processed_records,
        total_records,
    ):
        split_count = 0
        overflow_count = 0
        missing_count = 0
        shipment_type_issue_count = 0
        quantity_issue_orders = []
        # Keep warnings local to each cell, including cells in the first row.
        template_styles = {cell.column: copy(cell._style) for cell in output_sheet[2]}
        for row_offset, record in enumerate(records, start=1):
            control.checkpoint()
            output_row = row_offset + 1
            if output_row > 2:
                clone_template_row(output_sheet, 2, output_row, template_styles)
            else:
                for cell in output_sheet[2]:
                    cell._style = copy(template_styles[cell.column])

            address_text = (
                combine_one_piece_address(record)
                if source_type == "一件代发表格"
                else combine_blackcat_address(record)
            )
            address = split_japanese_address(address_text)
            if address["was_split"]:
                split_count += 1
            if address["overflow"]:
                overflow_count += 1

            if source_type == "一件代发表格":
                item_text, quantity_issue = resolve_sku_quantities(
                    record["sku"], record["quantity"]
                )
                ad_value, ac_value = split_item_text_for_ad(item_text)
                ab_value = record["shelf"]
                if is_strict_single_sku(record):
                    ab_value = make_pdf_label_marker(
                        record["shelf"], record["customer_id"], record["reference"]
                    )
            else:
                quantity_issue = None
                ab_value = record["sku"]
                ac_value = ""
                ad_value = record["detail"]

            shipment_type, shipment_type_issue = resolve_shipment_type(
                record["shipping_method"]
                if source_type == "一件代发表格"
                else record["remark"]
            )
            if quantity_issue:
                quantity_issue_orders.append(record["reference"])
            if shipment_type_issue:
                shipment_type_issue_count += 1

            values = {
                "A": record["reference"], "B": shipment_type,
                "E": datetime.now().strftime("%Y%m%d"),
                "I": canonical_phone(record["phone"]) or record["phone"],
                "K": canonical_postal(record["postal"]) or record["postal"],
                "L": address["L"], "M": address["M"],
                "N": address["N"], "O": address["O"], "P": record["recipient"],
                "AB": ab_value, "AC": ac_value, "AD": ad_value,
            }
            if source_type == "一件代发表格":
                values["T"] = canonical_phone(record["requester_phone"])
            for column, value in values.items():
                set_text(output_sheet, f"{column}{output_row}", value)

            if address["was_split"]:
                for column in ("L", "M", "N", "O"):
                    if address[column]:
                        output_sheet[f"{column}{output_row}"].fill = MARK_ADDRESS_SPLIT
            if address["overflow"]:
                output_sheet[f"O{output_row}"].fill = MARK_ADDRESS_OVERFLOW
            if quantity_issue:
                output_sheet[f"AD{output_row}"].fill = MARK_QUANTITY_ISSUE
            if shipment_type_issue:
                output_sheet[f"B{output_row}"].fill = MARK_SHIPMENT_TYPE_ISSUE

            missing_columns = [
                column for column, value in (
                    ("I", record["phone"]), ("K", record["postal"]),
                    ("L", address["L"]), ("P", record["recipient"]),
                ) if not value
            ]
            if missing_columns:
                missing_count += 1
                for column in missing_columns:
                    output_sheet[f"{column}{output_row}"].fill = MARK_MISSING_REQUIRED

            current = processed_records + row_offset
            if should_report_progress(current, total_records):
                report_progress(
                    progress_callback,
                    "writing",
                    f"正在写入上传表（{current}/{total_records}）",
                    current,
                    total_records,
                )

        return {
            "split_count": split_count,
            "overflow_count": overflow_count,
            "missing_count": missing_count,
            "shipment_type_issue_count": shipment_type_issue_count,
            "quantity_issue_orders": quantity_issue_orders,
        }

    def read_one_piece_row(self, row, header_map):
        reference_raw = read_raw(row, header_map, "参考单号")
        phone_raw = read_raw(row, header_map, "收件电话")
        return {
            "reference": norm(reference_raw),
            "reference_is_text": isinstance(reference_raw, str),
            "phone": norm(phone_raw),
            "phone_is_text": isinstance(phone_raw, str),
            "postal": read(row, header_map, "收件邮编"),
            "recipient": read(row, header_map, "收件人"),
            "prefecture": read(row, header_map, "州"),
            "city": read(row, header_map, "城市"),
            "street": read(row, header_map, "地址"),
            "apartment": read(row, header_map, "地址2"),
            "shelf": read(row, header_map, "货架"),
            "customer_id": read(row, header_map, "客户编号"),
            "sku": read(row, header_map, "SKU"),
            "quantity": read(row, header_map, "数量"),
            "shipping_method": read(row, header_map, "运输方式"),
        }

    def read_new_blackcat_row(self, row, header_map):
        return {
            "reference": read(row, header_map, "单号"),
            "phone": read(row, header_map, "收件人电话"),
            "postal": read(row, header_map, "收件邮编"),
            "recipient": read(row, header_map, "收件姓名"),
            "address": read(row, header_map, "收件地址"),
            "detail_address": read(row, header_map, "详细地址"),
            "sku": read(row, header_map, "sku"),
            "detail": read(row, header_map, "明细"),
            "remark": read(row, header_map, "备注"),
        }
