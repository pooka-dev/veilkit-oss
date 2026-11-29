"""Validate umya worksheet references and compact the shared-string table."""

import re
from io import BytesIO
from zipfile import ZipFile

from lxml import etree

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_SST = "xl/sharedStrings.xml"
_CELL_PATH = f"{_NS}sheetData/{_NS}row/{_NS}c"
_FORMULA = f"{_NS}f"
_VALUE = f"{_NS}v"
_INLINE = f"{_NS}is"
_RICH_RUN = f"{_NS}r"
_INDEX = re.compile(r"[0-9]{1,7}")
_NATIVE_TEXT = re.compile(rb"<t(?:\s[^<>]*)?>[^<]*</t>")
_NATIVE_FORMULA = re.compile(rb"<f(?:\s[^<>]*)?>[^<]*</f>")
_TEXT_CACHE_TYPES = {"s", "str", "inlineStr"}
_SUPPORTED_ERRORS = {
    "#DIV/0!",
    "#N/A",
    "#NAME?",
    "#NUM!",
    "#VALUE!",
    "#REF!",
    "#NULL!",
    "#DATA!",
}


def _escape_native_cr(data: bytes, pattern: re.Pattern[bytes]) -> bytes:
    declaration_end = data.find(b"?>\r\n", 0, 128)
    if data.find(b"\r", declaration_end + 4 if declaration_end >= 0 else 0) >= 0:
        # Escape umya's literal CR before XML parsing normalizes it to LF.
        return pattern.sub(lambda match: match[0].replace(b"\r", b"&#13;"), data)
    return data


def _xml(data: bytes) -> etree._Element:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    root = etree.fromstring(data, parser=parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError("Document types are unsupported in XLSX")
    return root


def _shared_table(
    archive: ZipFile, *, preserve_native_cr: bool
) -> etree._Element | None:
    rels = _xml(archive.read("xl/_rels/workbook.xml.rels"))
    refs = [
        rel
        for rel in rels.findall(f"{_REL_NS}Relationship")
        if rel.get("Type", "").endswith("/sharedStrings")
    ]
    present = _SST in archive.namelist()
    if not refs and not present:
        return None
    if (
        len(refs) != 1
        or not present
        or refs[0].get("Target") not in {"sharedStrings.xml", f"/{_SST}"}
        or refs[0].get("TargetMode") == "External"
    ):
        raise ValueError("Unsupported XLSX shared-string relationship")
    data = archive.read(_SST)
    table = _xml(_escape_native_cr(data, _NATIVE_TEXT) if preserve_native_cr else data)
    if table.tag != f"{_NS}sst":
        raise ValueError("Invalid XLSX shared-string table")
    return table


def _validate_native_namespace(root: etree._Element) -> None:
    # umya reads SpreadsheetML by qualified name.
    if any(node.prefix for node in root.iter(f"{_NS}*")):
        raise ValueError("The umya engine requires default SpreadsheetML namespaces")


def compact(
    data: bytes,
    worksheets: set[str],
    *,
    validate_coordinate,
    prune: bool,
) -> bytes:
    """Remap live indices in every worksheet, including hidden sheets."""
    try:
        with ZipFile(BytesIO(data)) as source:
            names = source.namelist()
            if len({name.casefold() for name in names}) != len(names):
                raise ValueError("Ambiguous XLSX package member names")
            if any(
                name.startswith("xl/worksheets/")
                and name.endswith(".xml")
                and name not in worksheets
                for name in names
            ):
                raise ValueError("XLSX containing an orphan worksheet is unsupported")
            table = _shared_table(source, preserve_native_cr=prune)
            if not prune:
                for part in ("xl/workbook.xml", "xl/styles.xml"):
                    if part in names:
                        _validate_native_namespace(_xml(source.read(part)))
                if table is not None:
                    _validate_native_namespace(table)
            strings = [] if table is None else table.findall(f"{_NS}si")
            if not prune and any(
                not any(node.text for node in item.iter(f"{_NS}t")) for item in strings
            ):
                raise ValueError(
                    "The umya engine does not support empty shared-string records"
                )
            sheets: dict[str, etree._Element] = {}
            references: dict[str, list[tuple[etree._Element, int]]] = {}
            changed: set[str] = set()
            used: set[int] = set()
            for name in worksheets:
                payload = source.read(name)
                if prune:
                    escaped = _escape_native_cr(payload, _NATIVE_FORMULA)
                    if escaped != payload:
                        changed.add(name)
                    payload = escaped
                root = _xml(payload)
                if root.tag != f"{_NS}worksheet":
                    raise ValueError("Unsupported XLSX worksheet XML")
                if not prune:
                    _validate_native_namespace(root)
                refs: list[tuple[etree._Element, int]] = []
                for cell in root.iterfind(_CELL_PATH):
                    cell_type = cell.get("t")
                    if prune and cell_type not in _TEXT_CACHE_TYPES:
                        continue
                    if not prune:
                        validate_coordinate(cell.get("r", ""))
                    formula = cell.find(_FORMULA)
                    if (
                        not prune
                        and formula is not None
                        and formula.get("t", "normal") not in {"normal", "shared"}
                    ):
                        raise ValueError(
                            "The umya engine does not support this Excel formula type"
                        )
                    if not prune and cell_type == "d":
                        raise ValueError(
                            "The umya engine does not support ISO date cells"
                        )
                    if (
                        not prune
                        and cell_type == "e"
                        and cell.findtext(_VALUE) not in _SUPPORTED_ERRORS
                    ):
                        raise ValueError(
                            "The umya engine does not support this Excel error value"
                        )
                    if cell_type not in _TEXT_CACHE_TYPES:
                        continue
                    value = cell.find(_VALUE)
                    inline = cell.find(_INLINE)
                    if (
                        not prune
                        and inline is not None
                        and inline.find(_RICH_RUN) is not None
                    ):
                        raise ValueError(
                            "The umya engine does not support inline rich text"
                        )
                    if cell_type == "s":
                        index = "" if value is None else (value.text or "")
                        if _INDEX.fullmatch(index) is None:
                            raise ValueError("Invalid XLSX shared-string reference")
                        old = int(index)
                        if old >= len(strings):
                            raise ValueError("Invalid XLSX shared-string reference")
                    if formula is not None:
                        # Formula caches can expose the original cell text.
                        if value is not None:
                            cell.remove(value)
                        if inline is not None:
                            cell.remove(inline)
                        del cell.attrib["t"]
                        changed.add(name)
                    elif prune and cell_type == "s":
                        assert value is not None
                        refs.append((value, old))
                        used.add(old)
                if refs:
                    references[name] = refs
                if refs or name in changed:
                    sheets[name] = root
            replacements: dict[str, bytes] = {}
            if prune and table is not None:
                remapped = {old: new for new, old in enumerate(sorted(used))}
                retained = {strings[index] for index in used}
                table[:] = [
                    item for item in table if item.tag != f"{_NS}si" or item in retained
                ]
                table.set("count", str(sum(map(len, references.values()))))
                table.set("uniqueCount", str(len(used)))
                replacements[_SST] = etree.tostring(table, encoding="UTF-8")
                for name, refs in references.items():
                    for value, old in refs:
                        if remapped[old] != old:
                            value.text = str(remapped[old])
                            changed.add(name)
            for name in changed:
                replacements[name] = etree.tostring(sheets[name], encoding="UTF-8")
            if not replacements:
                return data
            packed = BytesIO()
            with ZipFile(packed, "w") as target:
                for entry in source.infolist():
                    payload = replacements.get(entry.filename)
                    target.writestr(
                        entry, source.read(entry) if payload is None else payload
                    )
            return packed.getvalue()
    except (KeyError, etree.XMLSyntaxError) as error:
        raise ValueError("Invalid or unsupported XLSX workbook XML") from error
