"""Replace scoped or semantic tokens with original values loaded from a keyset."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import accumulate
from typing import Literal

from ._edits import EditText, TextEdit, apply_edits
from ._keyset_store import (
    KeysetEntry,
    KeysetReader,
    KeysetRecord,
    _load_typed_record,
    _validate_keyset_id,
)
from ._length import _load_length_document, _load_length_text
from ._tokens import (
    TokenMode,
    TokenProfile,
    _is_ascii_ident,
    _resolve_token_profile,
    _semantic_damaged_pattern,
    _semantic_pattern,
    _semantic_scope,
    _token_prefix,
)

__all__ = [
    "RestoredSpan",
    "RestoredText",
    "UnrestoredToken",
    "UnveilReport",
    "unveil",
    "unveil_with_spans",
]

UnrestoredReason = Literal["missing", "other_keyset", "malformed", "synthetic_number"]
_TOKEN_MARK = "[[veilkit:"
_KEY_TOKEN = re.compile(r"\[\[veilkit:([0-9a-f]{32}):(?:cell:)?[1-9][0-9]*\]\]")
_DAMAGED_TOKEN = re.compile(r"\[\[veilkit:[^\s\[\]]{0,64}\]{0,2}")


@dataclass(frozen=True, slots=True)
class RestoredSpan:
    """One exact replacement in the restored string, using Python string offsets."""

    start: int
    end: int
    original: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class UnrestoredToken:
    """A token-like range that restoration left unchanged, in restored offsets.

    missing: the keyset has no text value for this token.
    other_keyset: a valid token from another keyset.
    malformed: a damaged or truncated token.
    synthetic_number: a synthetic tool-call number left in conversation text.
    """

    start: int
    end: int
    reason: UnrestoredReason


@dataclass(frozen=True, slots=True)
class UnveilReport:
    """Tokens left in the restored text. It never contains original values."""

    unrestored: tuple[UnrestoredToken, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.unrestored


@dataclass(frozen=True, slots=True)
class RestoredText:
    """Exact restored text and spans ordered by their occurrence."""

    text: str = field(repr=False)
    spans: tuple[RestoredSpan, ...]
    report: UnveilReport = field(default_factory=UnveilReport)


def _load_keyset_record(keyset_id: str, store: KeysetReader) -> KeysetRecord:
    _validate_keyset_id(keyset_id)
    return _load_typed_record(store, keyset_id)


def _load_keyset(keyset_id: str, store: KeysetReader) -> dict[str, str]:
    record = _load_keyset_record(keyset_id, store)
    return {str(entry.ordinal): entry.original for entry in record.entries}


def _infer_semantic_prefix(record: KeysetRecord, explicit: TokenProfile | None) -> str:
    if explicit is not None and explicit.mode == "semantic":
        return explicit.prefix
    if record.token_prefix:
        return record.token_prefix
    return "VK"


def _effective_unveil_mode(
    record: KeysetRecord,
    token_mode: TokenMode,
    token_profile: TokenProfile | None,
) -> tuple[TokenMode, str]:
    resolved_mode, _ = _resolve_token_profile(token_mode, token_profile)
    if (
        token_mode == "key"
        and token_profile is None
        and record.token_mode == "semantic"
    ):
        return "semantic", _infer_semantic_prefix(record, None)
    if resolved_mode == "semantic":
        return "semantic", _infer_semantic_prefix(record, token_profile)
    return resolved_mode, "VK"


def _restoration_edits(
    keyset_id: str,
    saved: KeysetRecord | dict[str, str],
    *,
    token_mode: TokenMode = "key",
    semantic_prefix: str = "VK",
) -> EditText:
    if isinstance(saved, KeysetRecord):
        text_entries: dict[str, KeysetEntry] = {
            str(entry.ordinal): entry
            for entry in saved.entries
            if entry.data_type == "text"
        }
    else:
        text_entries = {
            ordinal: KeysetEntry(ordinal=int(ordinal), original=original)
            for ordinal, original in saved.items()
        }

    if token_mode == "semantic":
        pattern = _semantic_pattern(semantic_prefix)
        scope = _semantic_scope(keyset_id)

        def semantic_edits(text: str, _whole: bool) -> list[TextEdit]:
            if f"{semantic_prefix}_" not in text:
                return []
            found: list[TextEdit] = []
            for match in pattern.finditer(text):
                if match[1] != scope:
                    continue
                entry = text_entries.get(match[3])
                if entry is None:
                    continue
                if entry.token is not None and entry.token != match[0]:
                    continue
                found.append((match.start(), match.end(), entry.original))
            return found

        return semantic_edits

    prefix = re.escape(_token_prefix(keyset_id))
    tokens = re.compile(prefix + r"([1-9][0-9]*)\]\]")

    def key_edits(text: str, _whole: bool) -> list[TextEdit]:
        return [
            (match.start(), match.end(), entry.original)
            for match in tokens.finditer(text)
            if (entry := text_entries.get(match[1])) is not None
        ]

    return key_edits


def _restorer(
    keyset_id: str,
    store: KeysetReader,
    *,
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
) -> tuple[EditText, TokenMode, str]:
    record = _load_keyset_record(keyset_id, store)
    mode, prefix = _effective_unveil_mode(record, token_mode, token_profile)
    return (
        _restoration_edits(keyset_id, record, token_mode=mode, semantic_prefix=prefix),
        mode,
        prefix,
    )


def _text_edits(
    text: str,
    keyset_id: str,
    store: KeysetReader,
    token_mode: TokenMode,
    token_profile: TokenProfile | None = None,
) -> tuple[list[TextEdit], TokenMode, str]:
    resolved_mode, _ = _resolve_token_profile(token_mode, token_profile)
    if resolved_mode == "length":
        return _load_length_text(text, keyset_id, store), "length", "VK"
    restorer, mode, prefix = _restorer(
        keyset_id, store, token_mode=token_mode, token_profile=token_profile
    )
    return restorer(text, False), mode, prefix


def unveil(
    text: str,
    keyset_id: str,
    store: KeysetReader,
    *,
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
) -> str:
    """Restore scoped, semantic, or same-length masks using the selected keyset."""
    edits, _, _ = _text_edits(text, keyset_id, store, token_mode, token_profile)
    return apply_edits(text, edits)


def _token_issues(
    text: str,
    keyset_id: str,
    edits: Sequence[TextEdit] = (),
    *,
    token_mode: TokenMode = "key",
    semantic_prefix: str = "VK",
) -> list[tuple[int, int, UnrestoredReason]]:
    restored = {(start, end) for start, end, _ in edits}
    starts = [start for start, _, _ in edits]
    found: list[tuple[int, int, UnrestoredReason]] = []
    occupied: list[tuple[int, int]] = []

    semantic_mark = f"{semantic_prefix}_"
    sem_re = _semantic_pattern(semantic_prefix) if token_mode == "semantic" else None
    scope = _semantic_scope(keyset_id)

    if _TOKEN_MARK in text:
        position = 0
        while (start := text.find(_TOKEN_MARK, position)) != -1:
            if (token := _KEY_TOKEN.match(text, start)) is not None:
                end = token.end()
                if (start, end) not in restored:
                    reason: UnrestoredReason = (
                        "missing" if token[1] == keyset_id else "other_keyset"
                    )
                    found.append((start, end, reason))
                    occupied.append((start, end))
            else:
                damaged = _DAMAGED_TOKEN.match(text, start)
                end = damaged.end() if damaged is not None else start + len(_TOKEN_MARK)
                following = bisect_right(starts, start)
                if following < len(starts):
                    end = min(end, starts[following])
                # Stop damaged key-token span before any embedded semantic token.
                if sem_re is not None:
                    embedded = sem_re.search(text, start + len(_TOKEN_MARK), end)
                    if embedded is not None:
                        end = min(end, embedded.start())
                found.append((start, end, "malformed"))
                occupied.append((start, end))
            position = end

    if token_mode == "semantic" and semantic_mark in text:
        assert sem_re is not None
        dmg_re = _semantic_damaged_pattern(semantic_prefix, scope)
        position = 0
        while (start := text.find(semantic_mark, position)) != -1:
            if start > 0 and _is_ascii_ident(text[start - 1]):
                position = start + len(semantic_mark)
                continue
            if any(left <= start < right for left, right in occupied):
                position = start + len(semantic_mark)
                continue
            if (token := sem_re.match(text, start)) is not None:
                end = token.end()
                if (start, end) not in restored:
                    reason = "missing" if token[1] == scope else "other_keyset"
                    found.append((start, end, reason))
                position = end
            elif (damaged := dmg_re.match(text, start)) is not None:
                end = damaged.end()
                following = bisect_right(starts, start)
                if following < len(starts):
                    end = min(end, starts[following])
                if end > start:
                    found.append((start, end, "malformed"))
                position = max(end, start + len(semantic_mark))
            else:
                position = start + len(semantic_mark)

    if len(found) > 1:
        found.sort()
    return found


def _trace_restoration(
    text: str,
    edits: list[TextEdit],
    keyset_id: str | None = None,
    *,
    token_mode: TokenMode = "key",
    semantic_prefix: str = "VK",
) -> RestoredText:
    spans = []
    nested: list[tuple[int, int, UnrestoredReason]] = []
    semantic_mark = f"{semantic_prefix}_"
    shift = 0
    for start, end, original in edits:
        restored_start = start + shift
        restored_end = restored_start + len(original)
        spans.append(RestoredSpan(restored_start, restored_end, original))
        if keyset_id is not None and (
            _TOKEN_MARK in original
            or (token_mode == "semantic" and semantic_mark in original)
        ):
            # A restored value can bring back a token from an earlier keyset.
            nested.extend(
                (restored_start + inner_start, restored_start + inner_end, reason)
                for inner_start, inner_end, reason in _token_issues(
                    original,
                    keyset_id,
                    token_mode=token_mode,
                    semantic_prefix=semantic_prefix,
                )
            )
        shift = restored_end - end
    report = UnveilReport()
    if keyset_id is not None:
        found = nested
        if _TOKEN_MARK in text or (token_mode == "semantic" and semantic_mark in text):
            # Unrestored ranges never overlap an edit, so the preceding shift applies.
            ends = [end for _, end, _ in edits]
            shifts = [
                0,
                *accumulate(len(new) - (end - start) for start, end, new in edits),
            ]
            found = sorted(
                [
                    (
                        start + (moved := shifts[bisect_right(ends, start)]),
                        end + moved,
                        reason,
                    )
                    for start, end, reason in _token_issues(
                        text,
                        keyset_id,
                        edits,
                        token_mode=token_mode,
                        semantic_prefix=semantic_prefix,
                    )
                ]
                + nested
            )
        report = UnveilReport(tuple(UnrestoredToken(*item) for item in found))
    return RestoredText(apply_edits(text, edits), tuple(spans), report)


def unveil_with_spans(
    text: str,
    keyset_id: str,
    store: KeysetReader,
    *,
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
) -> RestoredText:
    """Restore original values, record their spans, and report tokens left behind."""
    edits, mode, prefix = _text_edits(text, keyset_id, store, token_mode, token_profile)
    return _trace_restoration(
        text, edits, keyset_id, token_mode=mode, semantic_prefix=prefix
    )


def _unveil_file(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    rewrite: Callable[[bytes, EditText], bytes],
    *,
    kind: str,
    token_mode: TokenMode,
    token_profile: TokenProfile | None = None,
) -> bytes:
    resolved_mode, _ = _resolve_token_profile(token_mode, token_profile)
    if resolved_mode == "length":
        return _load_length_document(data, keyset_id, store, kind)
    record = _load_keyset_record(keyset_id, store)
    mode, prefix = _effective_unveil_mode(record, token_mode, token_profile)
    edit = _restoration_edits(
        keyset_id, record, token_mode=mode, semantic_prefix=prefix
    )
    if kind in {"docx", "hwpx", "pptx"}:
        from .documents._office_values import restore_links

        data = restore_links(data, kind, keyset_id, record, semantic_prefix=prefix)
    restored = rewrite(data, edit)
    if kind in {"docx", "hwpx", "pptx"}:
        from .documents._office_values import visit

        restored = visit(restored, kind, edit)
    return restored
