"""Change text cells inside an .xlsx without rewriting the rest of the file.

Yamato B2 Cloud accepted the exported template but rejected every row after
openpyxl had loaded and saved it. So the original package is copied part by part
and only the edited cells (and removed rows) differ.
"""
import posixpath
import re
from xml.sax.saxutils import escape
import zipfile

from openpyxl.utils import column_index_from_string, get_column_letter

ROW = re.compile(r"<row\b[^>]*/>|<row\b[^>]*>.*?</row>", re.S)
CELL = re.compile(r"<c\b[^>]*/>|<c\b[^>]*>.*?</c>", re.S)
RELATION = re.compile(r"<Relationship\b[^>]*>")


class PatchError(Exception):
    """The workbook is stored in a way this module does not understand."""


def _attribute(tag, name):
    found = re.search(rf'\s{re.escape(name)}="([^"]*)"', tag[:tag.index(">")])
    return found.group(1) if found else None


def _relations(parts):
    text = parts["xl/_rels/workbook.xml.rels"].decode("utf-8")
    result = {}
    for tag in RELATION.findall(text):
        target = _attribute(tag, "Target")
        path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(f"xl/{target}")
        result[_attribute(tag, "Id")] = (_attribute(tag, "Type").rsplit("/", 1)[-1], path)
    return result


def _first_sheet(parts, relations):
    sheet = re.search(r"<sheet\b[^>]*>", parts["xl/workbook.xml"].decode("utf-8")).group(0)
    return relations[_attribute(sheet, "r:id")][1]


class _SharedStrings:
    """Appends texts to the shared string table, as the exporting system does."""
    def __init__(self, xml):
        self.xml, self.items, self.index = xml, [], {}
        self.next = len(re.findall(r"<si\b", xml))

    def cell(self, text):
        if text not in self.index:
            self.index[text] = self.next + len(self.items)
            space = ' xml:space="preserve"' if text != text.strip() else ""
            self.items.append(f"<si><t{space}>{escape(text)}</t></si>")
        return 's', f"<v>{self.index[text]}</v>"

    def result(self):
        xml = self.xml.replace("</sst>", "".join(self.items) + "</sst>")
        return re.sub(r'uniqueCount="\d+"', f'uniqueCount="{self.next + len(self.items)}"', xml, count=1)


def _inline(text):
    return "inlineStr", f'<is><t xml:space="preserve">{escape(text)}</t></is>'


def _set_cell(row_xml, row, column, make_cell, text):
    reference = f"{get_column_letter(column)}{row}"
    kind, body = make_cell(text)
    for match in CELL.finditer(row_xml):
        current = _attribute(match.group(0), "r")
        position = column_index_from_string(re.match(r"[A-Z]+", current).group(0))
        if position < column:
            continue
        style = _attribute(match.group(0), "s") if position == column else None
        new = f'<c r="{reference}"' + (f' s="{style}"' if style else "") + f' t="{kind}">{body}</c>'
        end = match.end() if position == column else match.start()
        return row_xml[:match.start()] + new + row_xml[end:]
    if not row_xml.endswith("</row>"):
        raise PatchError("row without cells")
    return row_xml[:-len("</row>")] + f'<c r="{reference}" t="{kind}">{body}</c></row>'


def _move_row(row_xml, old, new):
    if old == new:
        return row_xml
    row_xml = re.sub(rf'^(<row\b[^>]*?\sr=")({old})(")', rf"\g<1>{new}\g<3>", row_xml)
    return re.sub(rf'(<c\b[^>]*?\sr="[A-Z]+){old}(")', rf"\g<1>{new}\g<2>", row_xml)


def patch_column(source, target, column, texts):
    """Copy source to target, keeping the header and the rows in texts {row: text}."""
    with zipfile.ZipFile(source) as archive:
        entries = archive.infolist()
        parts = {entry.filename: archive.read(entry) for entry in entries}
    try:
        relations = _relations(parts)
        sheet_path = _first_sheet(parts, relations)
        sheet = parts[sheet_path].decode("utf-8")
        strings_path = next((path for kind, path in relations.values() if kind == "sharedStrings"), None)
    except (KeyError, AttributeError, UnicodeDecodeError) as error:
        raise PatchError("unexpected workbook parts") from error
    strings = _SharedStrings(parts[strings_path].decode("utf-8")) if strings_path in parts else None
    make_cell = strings.cell if strings else _inline

    rows, edited, number = [], set(), 1
    for match in ROW.finditer(sheet):
        row_xml, row = match.group(0), int(_attribute(match.group(0), "r") or 0)
        if row == 1:
            rows.append(row_xml)
        elif row in texts:
            number += 1
            rows.append(_move_row(_set_cell(row_xml, row, column, make_cell, texts[row]), row, number))
            edited.add(row)
    if edited != set(texts):
        raise PatchError("rows not found")
    start, end = sheet.index("<sheetData>") + len("<sheetData>"), sheet.index("</sheetData>")
    sheet = sheet[:start] + "".join(rows) + sheet[end:]
    sheet = re.sub(r'(<dimension ref="A1:[A-Z]+)\d+(")', rf"\g<1>{number}\g<2>", sheet, count=1)
    parts[sheet_path] = sheet.encode("utf-8")
    if strings:
        parts[strings_path] = strings.result().encode("utf-8")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry in entries:
            archive.writestr(entry, parts[entry.filename])
