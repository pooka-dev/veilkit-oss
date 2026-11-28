"""Experimental Rust XLSX read-to-write path for values exports."""

from types import ModuleType
from typing import Literal

from ._files import PseudonymizedFile, apply_edits, check_zip
from ._keyset_store import KeysetStore
from ._text import _load_keyset, _Pseudonymizer
from .xlsx import _MAX_COLUMN, _MAX_ROW, _bounds, _preflight, _validate_scope


def _backend() -> ModuleType:
    try:
        import veilkit_native_xlsx
    except ImportError:
        raise ImportError(
            "XLSX bulk exports require the veilkit-native-xlsx experiment wheel."
        ) from None
    return veilkit_native_xlsx


def pseudonymize(
    data: bytes,
    store: KeysetStore,
    *,
    sheet: str | None = None,
    rows: tuple[int, int] | None = None,
    columns: tuple[int, int] | None = None,
    header_rows: int = 1,
    mode: Literal["all", "pii"] = "all",
) -> PseudonymizedFile:
    """Read, mask and export cell values to a newly generated XLSX workbook."""
    _validate_scope(sheet, header_rows, mode)
    row_bounds = _bounds(rows, _MAX_ROW, "rows")
    column_bounds = _bounds(columns, _MAX_COLUMN, "columns")
    native = _backend()
    _preflight(data, validate_grid=True)
    pseudonymizer = _Pseudonymizer()

    def edit_batch(texts: list[str]) -> list[str]:
        return [apply_edits(text, pseudonymizer.edits(text, False)) for text in texts]

    output, originals = native.mask(
        data,
        pseudonymizer.keyset_id,
        sheet,
        row_bounds,
        column_bounds,
        header_rows,
        edit_batch if mode == "pii" else None,
    )
    check_zip(output)
    if mode == "pii":
        pseudonymizer.save(store)
    else:
        store._save(pseudonymizer.keyset_id, tuple(originals))
    return PseudonymizedFile(output, pseudonymizer.keyset_id)


def restore(data: bytes, keyset_id: str, store: KeysetStore) -> bytes:
    """Restore exact keyset tokens and export the recovered workbook values."""
    native = _backend()
    originals = _load_keyset(keyset_id, store)
    _preflight(data, validate_grid=True)
    output = native.restore(data, keyset_id, originals)
    check_zip(output)
    return output
