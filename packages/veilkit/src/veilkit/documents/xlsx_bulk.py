"""Experimental Rust XLSX read-to-write path for values exports."""

from types import ModuleType
from typing import Literal

from .._detection import Detector, DictionaryMatcher
from .._edits import apply_edits
from .._keyset_store import KeysetReader, KeysetWriter, _require_file_snapshot
from .._length import (
    _load_length_document,
    _prepare_length_document,
    _save_length_document,
)
from .._policy import DetectionPolicy
from .._tokens import (
    TokenMode,
    _image_value_prefix,
    _stored_value_prefix,
    _validate_token_mode,
    _xlsx_cell_value_prefix,
)
from ..masking import PseudonymizedFile, _Pseudonymizer
from ..restoration import _load_keyset
from ._shared import check_zip
from ._xlsx_validation import (
    _MAX_COLUMN,
    _MAX_ROW,
    _bounds,
    _preflight,
    _validate_scope,
)


def _backend() -> ModuleType:
    try:
        import veilkit_native_xlsx
    except ImportError:
        from .._native_formats import install_hint

        raise ImportError(
            "XLSX bulk exports require the veilkit-native-xlsx wheel: "
            + install_hint("veilkit-native-xlsx")
        ) from None
    return veilkit_native_xlsx


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    sheet: str | None = None,
    rows: tuple[int, int] | None = None,
    columns: tuple[int, int] | None = None,
    header_rows: int = 1,
    mode: Literal["all", "pii"] = "all",
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
    token_mode: TokenMode = "key",
    detector: Detector | None = None,
) -> PseudonymizedFile:
    """Read, mask and export cell values to a newly generated XLSX workbook."""
    _validate_scope(sheet, header_rows)
    if mode not in ("all", "pii"):
        raise ValueError("mode must be 'pii' or 'all'")
    row_bounds = _bounds(rows, _MAX_ROW, "rows")
    column_bounds = _bounds(columns, _MAX_COLUMN, "columns")
    pseudonymizer = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        token_mode=token_mode,
        detector=detector,
    )
    if token_mode == "length":
        _require_file_snapshot(store)
        data = _prepare_length_document(data)
    native = _backend()
    _preflight(data, validate_grid=True)

    def edit_batch(texts: list[str]) -> list[str]:
        return [
            apply_edits(text, pseudonymizer.edits(text, mode == "all"))
            for text in texts
        ]

    output, originals = native.mask(
        data,
        pseudonymizer.keyset_id,
        sheet,
        row_bounds,
        column_bounds,
        header_rows,
        edit_batch if mode == "pii" or token_mode == "length" else None,
    )
    check_zip(output)
    if token_mode == "length":
        _save_length_document(data, output, pseudonymizer.keyset_id, store, "xlsx-bulk")
    elif mode == "pii":
        pseudonymizer.save(store)
    else:
        store._save(pseudonymizer.keyset_id, tuple(originals))
    return PseudonymizedFile(output, pseudonymizer.keyset_id)


def unveil(
    data: bytes, keyset_id: str, store: KeysetReader, *, token_mode: TokenMode = "key"
) -> bytes:
    """Restore exported values or recover the original workbook in length mode."""
    _validate_token_mode(token_mode)
    if token_mode == "length":
        return _load_length_document(data, keyset_id, store, "xlsx-bulk")
    native = _backend()
    originals = _load_keyset(keyset_id, store)
    cell_prefix = _xlsx_cell_value_prefix(keyset_id)
    image_prefix = _image_value_prefix(keyset_id)
    stored_value = _stored_value_prefix(keyset_id)
    for value in originals.values():
        if value.startswith(stored_value):
            if value.startswith(image_prefix):
                raise ValueError("Image keysets require image.unveil")
            if value.startswith(cell_prefix):
                raise ValueError("XLSX typed cell keysets require the openpyxl engine")
            raise ValueError("XLSX bulk restoration requires a text keyset")
    _preflight(data, validate_grid=True)
    output = native.restore(data, keyset_id, originals)
    check_zip(output)
    return output


pseudonymize = veil
restore = unveil
