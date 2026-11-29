"""Read the single worksheet of a bounded XLSX package without evaluating formulas."""

from __future__ import annotations

import io
import posixpath
import re
import zipfile
import zlib
from dataclasses import dataclass
from xml.etree import ElementTree

from evals.hydrogen_intake_validation import IntakeError

_SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_TYPE = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_WORKBOOK_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
_MAX_PARTS = 64
_MAX_EXPANDED_BYTES = 16 * 1024 * 1024
_MAX_XML_BYTES = 2 * 1024 * 1024
_MAX_SHARED_STRINGS = 4096
_CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
_ROW = re.compile(r"[1-9][0-9]{0,6}")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_XSTRING_ESCAPE = re.compile(r"_x([0-9A-Fa-f]{4})_")


@dataclass(frozen=True)
class WorkbookTable:
    """Keep worksheet order and names available for exact cell citations."""

    rows: list[list[str | None]]
    sheet_name: str

    def locate(self, row: int, column: int) -> str:
        """Represent a cell with its sheet name and A1 address."""
        name = self.sheet_name
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", name) is None:
            name = "'" + name.replace("'", "''") + "'"
        return f"{name}!{chr(ord('A') + column - 1)}{row}"


def _validate_package(archive: zipfile.ZipFile) -> None:
    """Limit members and expanded size before opening any archive part."""
    parts = archive.infolist()
    names = [part.orig_filename.lower() for part in parts]
    if len(parts) > _MAX_PARTS or sum(part.file_size for part in parts) > _MAX_EXPANDED_BYTES:
        raise IntakeError(422, "The XLSX package exceeds the supported expanded size or part count.")
    if len(set(names)) != len(names) or any(
        name.startswith("/") or ".." in name.split("/") or "\\" in name or "\x00" in name
        for name in names
    ):
        raise IntakeError(422, "The XLSX package contains invalid or duplicate part names.")
    if any(part.flag_bits & 1 or part.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED} for part in parts):
        raise IntakeError(422, "Use an unencrypted XLSX with standard ZIP compression.")
    if any(
        name.startswith(("xl/activex/", "xl/embeddings/", "xl/externallinks/")) or "vbaproject" in name
        for name in names
    ):
        raise IntakeError(422, "Upload an XLSX without macros, embedded objects, or linked workbooks.")


def _xml(archive: zipfile.ZipFile, part: str) -> ElementTree.Element:
    """Parse a size-limited XML part with declarations for entities and DTDs disabled."""
    if archive.getinfo(part).file_size > _MAX_XML_BYTES:
        raise IntakeError(422, "An XLSX XML part exceeds the supported size.")
    with archive.open(part) as member:
        data = member.read(_MAX_XML_BYTES + 1)
    if len(data) > _MAX_XML_BYTES:
        raise IntakeError(422, "An XLSX XML part exceeds the supported size.")
    if b"\x00" in data or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise IntakeError(422, "Use ordinary XLSX XML without document or entity declarations.")
    return ElementTree.fromstring(data)


def _relationships(archive: zipfile.ZipFile, part: str) -> dict[str, ElementTree.Element]:
    """Read uniquely identified package relationships without resolving external targets."""
    root = _xml(archive, part)
    if root.tag != f"{_PACKAGE_REL}Relationships":
        raise IntakeError(422, "The XLSX package relationships are invalid.")
    result = {}
    for item in root.findall(f"{_PACKAGE_REL}Relationship"):
        identifier = item.get("Id")
        if not identifier or identifier in result:
            raise IntakeError(422, "The XLSX package relationships are invalid.")
        result[identifier] = item
    return result


def _related_part(relationship: ElementTree.Element, owner: str, expected_type: str) -> str:
    """Resolve a standard, relative or package-absolute internal part name."""
    target = relationship.get("Target", "")
    if (
        relationship.get("Type") != f"{_OFFICE_REL}/{expected_type}"
        or relationship.get("TargetMode", "Internal") != "Internal"
        or not target or any(char in target for char in ":?#\\\x00")
    ):
        raise IntakeError(422, "The XLSX refers to an unsupported workbook part.")
    path = posixpath.normpath(posixpath.join(posixpath.dirname(owner), target)).lstrip("/")
    if path == ".." or path.startswith("../"):
        raise IntakeError(422, "The XLSX refers to an invalid workbook part.")
    return path


def _display_text(element: ElementTree.Element) -> str:
    """Join plain or rich string runs and decode Excel's escaped characters."""
    parts = element.findall(f"{_SHEET}t") + element.findall(f"{_SHEET}r/{_SHEET}t")
    return _XSTRING_ESCAPE.sub(lambda item: chr(int(item[1], 16)), "".join(part.text or "" for part in parts))


def _shared_strings(archive: zipfile.ZipFile, part: str) -> list[str]:
    """Load a bounded table of referenced text values."""
    root = _xml(archive, part)
    entries = root.findall(f"{_SHEET}si")
    if root.tag != f"{_SHEET}sst" or len(entries) > _MAX_SHARED_STRINGS:
        raise IntakeError(422, "The XLSX shared strings are invalid or exceed the supported count.")
    return [_display_text(entry) for entry in entries]


def _cell_text(cell: ElementTree.Element, strings: list[str]) -> str | None:
    """Read text or a stored numeric scalar and reject errors, booleans, and typed dates."""
    kind = cell.get("t", "n")
    values = cell.findall(f"{_SHEET}v")
    inline = cell.findall(f"{_SHEET}is")
    if len(values) + len(inline) > 1:
        raise IntakeError(422, "Each XLSX cell must contain at most one value.")
    value = values[0].text if values else None
    if kind == "n" and not inline and (value is None or _NUMBER.fullmatch(value)):
        return value
    if kind == "str" and not inline:
        return _XSTRING_ESCAPE.sub(lambda item: chr(int(item[1], 16)), value) if value is not None else None
    if kind == "inlineStr" and inline:
        return _display_text(inline[0])
    if kind == "s" and value is not None and re.fullmatch(r"[0-9]{1,4}", value):
        index = int(value)
        if index < len(strings):
            return strings[index]
    raise IntakeError(422, "Use text and numbers in XLSX cells, with YYYY-MM-DD text for dates.")


def _sheet_rows(
    sheet: ElementTree.Element, strings: list[str], max_rows: int, max_columns: int,
) -> list[list[str | None]]:
    """Read the cells in order, preserving sparse coordinates and bounding the table dimensions."""
    if sheet.tag != f"{_SHEET}worksheet":
        raise IntakeError(422, "The XLSX must contain one worksheet.")
    if next(sheet.iter(f"{_SHEET}f"), None) is not None:
        raise IntakeError(422, "XLSX formulas are unsupported. Paste their values into the sheet.")
    if next(sheet.iter(f"{_SHEET}mergeCell"), None) is not None:
        raise IntakeError(422, "Use an XLSX table without merged cells.")
    table = sheet.findall(f"{_SHEET}sheetData")
    if len(table) != 1:
        raise IntakeError(422, "The XLSX must contain one worksheet data table.")
    rows: list[list[str | None]] = []
    for row in table[0].findall(f"{_SHEET}row"):
        index = row.get("r", str(len(rows) + 1))
        if _ROW.fullmatch(index) is None or not len(rows) < int(index) <= max_rows:
            raise IntakeError(422, "The XLSX row order or row count is unsupported.")
        row_number = int(index)
        cells: list[str | None] = []
        for cell in row.findall(f"{_SHEET}c"):
            position = cell.get("r")
            column = len(cells) + 1
            if position is not None:
                match = _CELL.fullmatch(position)
                if match is None or int(match[2]) != row_number:
                    raise IntakeError(422, "The XLSX contains an invalid cell address.")
                column = 0
                for letter in match[1]:
                    column = column * 26 + ord(letter) - ord("A") + 1
            if not len(cells) < column <= max_columns:
                raise IntakeError(422, "The XLSX column order or column count is unsupported.")
            cells.extend([None] * (column - len(cells) - 1))
            cells.append(_cell_text(cell, strings))
        rows.extend([] for _ in range(row_number - len(rows) - 1))
        rows.append(cells)
    return rows


def _read_package(archive: zipfile.ZipFile, max_rows: int, max_columns: int) -> WorkbookTable:
    """Resolve the workbook and sole worksheet using their package relationships."""
    _validate_package(archive)
    roots = _relationships(archive, "_rels/.rels")
    office_documents = [rel for rel in roots.values() if rel.get("Type") == f"{_OFFICE_REL}/officeDocument"]
    if len(office_documents) != 1:
        raise IntakeError(422, "The XLSX must contain one workbook.")
    workbook_part = _related_part(office_documents[0], "", "officeDocument")
    types = _xml(archive, "[Content_Types].xml")
    workbook_types = [
        item.get("ContentType") for item in types.findall(f"{_TYPE}Override")
        if item.get("PartName") == f"/{workbook_part}"
    ]
    if types.tag != f"{_TYPE}Types" or workbook_types != [_WORKBOOK_TYPE]:
        raise IntakeError(422, "Upload a standard XLSX workbook without macros.")

    workbook = _xml(archive, workbook_part)
    sheets = workbook.findall(f"{_SHEET}sheets/{_SHEET}sheet")
    if workbook.tag != f"{_SHEET}workbook" or len(sheets) != 1:
        raise IntakeError(422, "The XLSX must contain exactly one worksheet.")
    folder, filename = posixpath.split(workbook_part)
    relationships = _relationships(archive, posixpath.join(folder, "_rels", f"{filename}.rels"))
    sheet_name = sheets[0].get("name", "")
    relation = relationships.get(sheets[0].get(f"{{{_OFFICE_REL}}}id", ""))
    if relation is None or not 1 <= len(sheet_name) <= 31:
        raise IntakeError(422, "The XLSX worksheet name or relationship is invalid.")
    sheet_part = _related_part(relation, workbook_part, "worksheet")
    shared = [rel for rel in relationships.values() if rel.get("Type") == f"{_OFFICE_REL}/sharedStrings"]
    if len(shared) > 1:
        raise IntakeError(422, "The XLSX shared strings relationship is ambiguous.")
    strings = _shared_strings(archive, _related_part(shared[0], workbook_part, "sharedStrings")) if shared else []
    return WorkbookTable(_sheet_rows(_xml(archive, sheet_part), strings, max_rows, max_columns), sheet_name)


def read_workbook(source: bytes, *, max_rows: int, max_columns: int) -> WorkbookTable:
    """Accept a standard single-sheet XLSX and keep parser failures safe for API callers."""
    if not source.startswith(b"PK\x03\x04"):
        raise IntakeError(415, "The file does not have a valid XLSX signature.")
    try:
        with zipfile.ZipFile(io.BytesIO(source)) as archive:
            return _read_package(archive, max_rows, max_columns)
    except (zipfile.BadZipFile, ElementTree.ParseError, zlib.error, LookupError, ValueError, OSError, RuntimeError):
        raise IntakeError(422, "The XLSX workbook could not be read.") from None
