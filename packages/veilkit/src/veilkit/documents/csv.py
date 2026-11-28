"""Veil UTF-8 comma-separated records with the optional Rust wheel."""

from codecs import BOM_UTF8
from functools import partial
from typing import Literal

from .. import _native_formats
from .._detection import Detector, DictionaryMatcher
from .._edits import EditText, apply_edits
from .._keyset_store import KeysetReader, KeysetWriter
from .._policy import DetectionPolicy
from .._tokens import TokenMode
from ..masking import PseudonymizedFile, _Pseudonymizer, _veil_file
from ..restoration import _unveil_file

_LIMIT = 16 * 1024 * 1024


def _rewrite(
    data: bytes,
    edit: EditText,
    *,
    header: bool,
    columns: tuple[int, int] | None,
    whole: bool = False,
) -> bytes:
    if len(data) > _LIMIT:
        raise ValueError("CSV exceeds the 16 MiB input limit")
    prefix = BOM_UTF8 if data.startswith(BOM_UTF8) else b""
    native = _native_formats.load()

    def field(text: str) -> str | None:
        edits = edit(text, whole)
        return apply_edits(text, edits) if edits else None

    output = prefix + native.rewrite_csv(data, header, columns, field)
    if len(output) > _LIMIT:
        raise ValueError("CSV exceeds the 16 MiB output limit")
    return output


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    header: bool = True,
    columns: tuple[int, int] | None = None,
    mode: Literal["pii", "all"] = "pii",
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
    token_mode: TokenMode = "key",
    detector: Detector | None = None,
) -> PseudonymizedFile:
    """Mask cells in the inclusive one-based column scope."""
    if type(header) is not bool or mode not in ("all", "pii"):
        raise ValueError("Invalid CSV header or masking mode")
    if columns is not None and (
        not isinstance(columns, tuple)
        or len(columns) != 2
        or any(type(value) is not int for value in columns)
        or not 1 <= columns[0] <= columns[1] <= _LIMIT
    ):
        raise ValueError("CSV columns must be an inclusive one-based pair")
    veiler = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        token_mode=token_mode,
        detector=detector,
    )
    return _veil_file(
        data,
        store,
        partial(_rewrite, header=header, columns=columns, whole=mode == "all"),
        veiler,
        kind="csv",
    )


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    header: bool = True,
    token_mode: TokenMode = "key",
) -> bytes:
    """Restore CSV data-row tokens or recover the original file in length mode."""
    if type(header) is not bool:
        raise ValueError("CSV header must be a boolean")
    return _unveil_file(
        data,
        keyset_id,
        store,
        partial(_rewrite, header=header, columns=None),
        kind="csv",
        token_mode=token_mode,
    )


pseudonymize = veil
restore = unveil
