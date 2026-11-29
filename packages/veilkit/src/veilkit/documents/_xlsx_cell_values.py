"""Encode typed XLSX cell values in the string-based keyset."""

from datetime import date, datetime, time, timedelta
from json import dumps, loads
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring
from openpyxl.cell.cell import Cell
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.styles.numbers import FORMAT_GENERAL, is_date_format
from openpyxl.utils.exceptions import IllegalCharacterError
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
from openpyxl.xml.functions import tostring

_SCALARS = {"s": (str,), "n": (int, float), "b": (bool,), "e": (str,), "f": (str,)}
_DATES = {"date": date, "datetime": datetime, "time": time}


def length_basis(cell: Cell) -> str:
    """Use the parsed value or the expression for formula objects."""
    value = cell.value
    if isinstance(value, ArrayFormula):
        return value.text or value.ref
    if isinstance(value, DataTableFormula):
        return value.ref
    return str(value)


def pack(cell: Cell) -> str:
    kind, value = cell.data_type, cell.value
    if isinstance(value, CellRichText):
        kind = "rich"
        value = [
            [part.text, tostring(part.font.to_tree(), encoding="unicode")]
            if isinstance(part, TextBlock)
            else part
            for part in value
        ]
    elif isinstance(value, timedelta):
        kind, value = "duration", (value.days, value.seconds, value.microseconds)
    elif isinstance(value, (date, time)):
        kind, value = type(value).__name__, value.isoformat()
    elif isinstance(value, ArrayFormula):
        kind, value = "array", (value.ref, value.text)
    elif isinstance(value, DataTableFormula):
        kind, value = "dataTable", vars(value)
    elif type(value) not in _SCALARS.get(kind, ()):
        raise ValueError("Unsupported XLSX cell value")

    try:
        return dumps((kind, value), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError("Unsupported XLSX cell value") from None


def _unpack(original: str):
    kind, value = loads(original)
    if type(value) in _SCALARS.get(kind, ()):
        return kind, value
    if kind in _DATES:
        return "d", _DATES[kind].fromisoformat(value)
    if kind == "duration":
        return "d", timedelta(*value)
    if kind == "array":
        return "f", ArrayFormula(*value)
    if kind == "dataTable":
        return "f", DataTableFormula(**value)
    if kind == "rich":
        return "s", CellRichText(
            [
                part
                if isinstance(part, str)
                else TextBlock(
                    InlineFont.from_tree(fromstring(part[1], forbid_dtd=True)), part[0]
                )
                for part in value
            ]
        )
    raise ValueError("Invalid XLSX cell type")


def restore_value(cell: Cell, original: str) -> None:
    try:
        kind, value = _unpack(original)
        if kind == "d":
            # Preserve the number format when a date or time is stored as ISO text.
            cell._value = value
        else:
            cell.value = value
        cell.data_type = kind
        if kind == "n" and is_date_format(cell.number_format):
            cell.number_format = FORMAT_GENERAL
    except (
        ParseError,
        DefusedXmlException,
        IllegalCharacterError,
        ValueError,
        TypeError,
        LookupError,
        OverflowError,
    ):
        raise ValueError("Invalid XLSX cell value in keyset") from None
