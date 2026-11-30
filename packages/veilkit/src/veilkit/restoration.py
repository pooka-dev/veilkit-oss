"""Replace scoped tokens with original values loaded from a keyset."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ._edits import EditText, TextEdit, apply_edits
from ._keyset_store import KeysetReader, _validate_keyset_id
from ._length import _load_length_document, _load_length_text
from ._tokens import (
    TokenMode,
    _stored_value_prefix,
    _token_prefix,
    _validate_token_mode,
)

__all__ = ["RestoredSpan", "RestoredText", "unveil", "unveil_with_spans"]


@dataclass(frozen=True, slots=True)
class RestoredSpan:
    """One exact replacement in the restored string, using Python string offsets."""

    start: int
    end: int
    original: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class RestoredText:
    """Exact restored text and spans ordered by their occurrence."""

    text: str = field(repr=False)
    spans: tuple[RestoredSpan, ...]


def _load_keyset(keyset_id: str, store: KeysetReader) -> dict[str, str]:
    _validate_keyset_id(keyset_id)
    return store._load(keyset_id)


def _restoration_edits(keyset_id: str, by_ordinal: dict[str, str]) -> EditText:
    prefix = re.escape(_token_prefix(keyset_id))
    tokens = re.compile(prefix + r"([1-9][0-9]*)\]\]")
    format_entry = _stored_value_prefix(keyset_id)

    def edits(text: str, _whole: bool) -> list[TextEdit]:
        return [
            (match.start(), match.end(), original)
            for match in tokens.finditer(text)
            if (original := by_ordinal.get(match[1])) is not None
            and not original.startswith(format_entry)
        ]

    return edits


def _restorer(keyset_id: str, store: KeysetReader) -> EditText:
    return _restoration_edits(keyset_id, _load_keyset(keyset_id, store))


def _text_edits(
    text: str, keyset_id: str, store: KeysetReader, token_mode: TokenMode
) -> list[TextEdit]:
    _validate_token_mode(token_mode)
    if token_mode == "length":
        return _load_length_text(text, keyset_id, store)
    return _restorer(keyset_id, store)(text, False)


def unveil(
    text: str, keyset_id: str, store: KeysetReader, *, token_mode: TokenMode = "key"
) -> str:
    """Restore scoped tokens or same-length masks using the selected keyset."""
    return apply_edits(text, _text_edits(text, keyset_id, store, token_mode))


def _trace_restoration(text: str, edits: list[TextEdit]) -> RestoredText:
    spans = []
    shift = 0
    for start, end, original in edits:
        restored_start = start + shift
        restored_end = restored_start + len(original)
        spans.append(RestoredSpan(restored_start, restored_end, original))
        shift = restored_end - end
    return RestoredText(apply_edits(text, edits), tuple(spans))


def unveil_with_spans(
    text: str, keyset_id: str, store: KeysetReader, *, token_mode: TokenMode = "key"
) -> RestoredText:
    """Restore original values and record spans in the resulting string."""
    return _trace_restoration(text, _text_edits(text, keyset_id, store, token_mode))


def _unveil_file(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    rewrite: Callable[[bytes, EditText], bytes],
    *,
    kind: str,
    token_mode: TokenMode,
) -> bytes:
    _validate_token_mode(token_mode)
    if token_mode == "length":
        return _load_length_document(data, keyset_id, store, kind)
    originals = _load_keyset(keyset_id, store)
    edit = _restoration_edits(keyset_id, originals)
    if kind in {"docx", "hwpx"}:
        from .documents._office_values import restore_links

        data = restore_links(data, kind, keyset_id, originals)
    restored = rewrite(data, edit)
    if kind in {"docx", "hwpx"}:
        from .documents._office_values import visit

        restored = visit(restored, kind, edit)
    return restored
