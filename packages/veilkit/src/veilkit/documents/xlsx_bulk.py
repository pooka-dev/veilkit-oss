"""Experimental Rust XLSX read-to-write path for values exports."""

from types import ModuleType
from typing import Literal

from .._detection import (
    Detector,
    DictionaryMatcher,
    _check_builtins,
    _uses_numbers,
    _validate_options,
)
from .._edits import apply_edits
from .._keyset_store import KeysetReader, KeysetWriter, _require_file_snapshot
from .._length import (
    _load_length_document,
    _prepare_length_document,
    _save_length_document,
)
from .._policy import Policy, _check_policy
from .._tokens import TokenMode, _validate_token_mode
from ..masking import VeiledFile, _Pseudonymizer, _extract_session
from ..restoration import _load_keyset_record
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
    mode: Literal["all", "detect"] = "all",
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    token_mode: TokenMode = "key",
    detector: Detector | None = None,
    repeat_all: bool = False,
) -> VeiledFile:
    """Read, mask and export text cell values to a newly generated XLSX workbook."""
    if repeat_all is not False:
        # The native exporter has no document-wide repeat and residue pass.
        raise ValueError("XLSX bulk exports do not support repeat_all; use veilkit.xlsx")
    _validate_scope(sheet, header_rows)
    _validate_options(nouns, numbers)
    _check_policy(policy)
    _check_builtins(nouns, numbers, policy)
    if _uses_numbers(numbers, policy):
        # The native exporter reads text cells only and would keep numeric cells.
        raise ValueError(
            "XLSX bulk exports cannot mask numeric cells. "
            "Use veilkit.xlsx to mask numbers."
        )
    if mode not in ("all", "detect"):
        raise ValueError("mode must be 'detect' or 'all'")
    session = _extract_session(store)
    if token_mode == "semantic" or (
        session is not None and session.token_mode == "semantic"
    ):
        raise ValueError(
            "XLSX bulk exports support token_mode='key' or 'length'; "
            "use veilkit.xlsx for semantic tokens."
        )
    row_bounds = _bounds(rows, _MAX_ROW, "rows")
    column_bounds = _bounds(columns, _MAX_COLUMN, "columns")
    pseudonymizer = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        token_mode=token_mode,
        detector=detector,
        session=session,
    )
    if pseudonymizer.numbers or _uses_numbers(pseudonymizer.numbers, pseudonymizer.policy):
        raise ValueError(
            "XLSX bulk exports cannot mask numeric cells. "
            "Use veilkit.xlsx to mask numbers."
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
        (
            edit_batch
            if mode == "detect" or token_mode == "length" or session is not None
            else None
        ),
    )
    check_zip(output)
    if token_mode == "length":
        _save_length_document(data, output, pseudonymizer.keyset_id, store, "xlsx-bulk")
    elif mode == "detect" or session is not None:
        pseudonymizer.save(store)
    else:
        store._save(pseudonymizer.keyset_id, tuple(originals))
    return VeiledFile(output, pseudonymizer.keyset_id)


def unveil(
    data: bytes, keyset_id: str, store: KeysetReader, *, token_mode: TokenMode = "key"
) -> bytes:
    """Restore exported values or recover the original workbook in length mode."""
    _validate_token_mode(token_mode)
    if token_mode == "semantic":
        raise ValueError(
            "XLSX bulk exports support token_mode='key' or 'length'; "
            "use veilkit.xlsx for semantic tokens."
        )
    if token_mode == "length":
        return _load_length_document(data, keyset_id, store, "xlsx-bulk")
    native = _backend()
    record = _load_keyset_record(keyset_id, store)
    if record.token_mode == "semantic":
        raise ValueError(
            "XLSX bulk exports support token_mode='key' or 'length'; "
            "use veilkit.xlsx for semantic tokens."
        )
    originals: dict[str, str] = {}
    for entry in record.entries:
        if entry.data_type in ("image_original", "image_pixels"):
            raise ValueError("Image keysets require image.unveil")
        if entry.data_type == "xlsx_cell":
            raise ValueError("XLSX typed cell keysets require the openpyxl engine")
        if entry.data_type != "text":
            raise ValueError("XLSX bulk restoration requires a text keyset")
        originals[str(entry.ordinal)] = entry.original
    _preflight(data, validate_grid=True)
    output = native.restore(data, keyset_id, originals)
    check_zip(output)
    return output
