"""Turn sensitive spans into scoped tokens and save their original values."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from ._custom_rules import Allowlist
from ._detection import (
    Detector,
    DictionaryMatcher,
    _check_builtins,
    _detect_custom,
    _merge_matches,
    _uses_numbers,
    _validate_options,
    detect,
)
from ._edits import EditText, TextEdit, apply_edits
from ._keyset_store import (
    EntryDataType,
    KeysetEntry,
    KeysetRecord,
    KeysetWriter,
    _require_file_snapshot,
    _save_typed_record,
)
from ._length import (
    LengthWidth,
    _length_mask,
    _prepare_length_document,
    _save_length_document,
    _save_length_text,
    _validate_length_options,
)
from ._policy import MaskMode, Policy, _check_policy, _whole_mode
from ._surfaces import SurfaceReport
from ._tokens import (
    TokenMode,
    TokenProfile,
    _resolve_token_profile,
    _semantic_pattern,
    _semantic_scope,
    _semantic_token,
    _token_prefix,
)

if TYPE_CHECKING:
    from .session import VeilSession

__all__ = ["VeiledFile", "VeiledText", "redact", "veil"]

RedactStyle = Literal["length", "label"]


@dataclass(frozen=True, slots=True)
class VeiledText:
    """Text with placeholders and the identifier needed to restore them."""

    text: str = field(repr=False)
    keyset_id: str


@dataclass(frozen=True, slots=True)
class VeiledFile:
    """An output artifact and the keyset identifier required to restore it."""

    data: bytes = field(repr=False)
    keyset_id: str
    surface_report: SurfaceReport | None = None
    page_reports: tuple[Any, ...] = ()


class _Pseudonymizer:
    def __init__(
        self,
        text: str = "",
        dictionary: DictionaryMatcher | None = None,
        *,
        nouns: bool = False,
        numbers: bool = False,
        policy: Policy | None = None,
        whole: bool = False,
        token_mode: TokenMode | None = None,
        token_profile: TokenProfile | None = None,
        detector: Detector | None = None,
        allowlist: Allowlist | None = None,
        session: VeilSession | None = None,
        preserve_newlines: bool = True,
        width: LengthWidth = "codepoint",
        redact_style: RedactStyle | None = None,
        redact_label: str | None = None,
        repeat_whole: bool = False,
    ) -> None:
        _validate_options(nouns, numbers)
        _check_policy(policy)
        _check_builtins(nouns, numbers, policy)
        _validate_length_options(preserve_newlines, width)
        if allowlist is not None and not isinstance(allowlist, Allowlist):
            raise TypeError("allowlist must be an Allowlist or None")
        if redact_style is not None and redact_style not in ("length", "label"):
            raise ValueError("style must be 'length' or 'label'")
        if redact_label is not None:
            if type(redact_label) is not str or not redact_label.strip():
                raise ValueError("label must be a nonempty string or None")
            if redact_style != "label":
                raise ValueError("label requires style='label'")
        explicit_mode = token_mode is not None
        requested_mode: TokenMode = "key" if token_mode is None else token_mode
        if session is not None and requested_mode == "length":
            raise ValueError("Shared VeilSession does not support token_mode='length'")
        resolved_mode, resolved_profile = _resolve_token_profile(
            requested_mode, token_profile
        )
        if (
            (redact_style is None and resolved_mode != "length")
            or redact_style == "label"
        ) and (not preserve_newlines or width != "codepoint"):
            raise ValueError(
                "preserve_newlines and width options require length masking"
            )
        self._session = session
        self._is_redactor = redact_style is not None
        self._redact_style = redact_style
        self._redact_label = redact_label
        self._temp_extra_token: re.Pattern[str] | None = None
        self._mask_wrapper: Callable[[str], str] | None = None
        self._final_length_fn: Callable[[str], int] | None = None
        self._final_utf16_units_fn: Callable[[str], int] | None = None
        self.preserve_newlines = preserve_newlines
        self.width: LengthWidth = width
        self.token_mode: TokenMode = resolved_mode
        self.token_profile: TokenProfile | None = resolved_profile
        self.semantic_prefix: str = (
            resolved_profile.prefix if resolved_profile is not None else "VK"
        )

        self.entries: list[KeysetEntry] = []
        self.ordinals: dict[str, int] = {}
        self._typed_ordinals: dict[tuple[str, str], int] = {}
        self._initial_count = 0

        self.document_values: set[str] | None = None
        self.dictionary = dictionary
        self.detector = detector
        self.allowlist = allowlist
        self.nouns = nouns
        self._base_nouns = nouns
        self._base_numbers = numbers
        self.numbers = _uses_numbers(numbers, policy)
        self.policy = policy
        self.whole = whole
        self.repeat_whole = repeat_whole

        if session is not None:
            session._bind_veiler(
                self,
                text,
                explicit_token_mode=explicit_mode,
                explicit_token_profile=token_profile,
            )
            _check_builtins(nouns, numbers, self.policy)
        else:
            self.keyset_id = uuid4().hex
            self.prefix = _token_prefix(self.keyset_id)
            while self._collision_in(text):
                self.keyset_id = uuid4().hex
                self.prefix = _token_prefix(self.keyset_id)

    @contextmanager
    def _override_policy(self, policy: Policy | None) -> Iterator[None]:
        if policy is None:
            yield
            return
        prev_policy = self.policy
        prev_nouns = self.nouns
        prev_numbers = self.numbers
        self.policy = policy
        self.nouns = False if not policy.builtins else self._base_nouns
        self.numbers = (
            False if not policy.builtins else _uses_numbers(self._base_numbers, policy)
        )
        try:
            yield
        finally:
            self.policy = prev_policy
            self.nouns = prev_nouns
            self.numbers = prev_numbers

    def _wrap_mask(self, masked: str) -> str:
        if self._mask_wrapper is not None:
            return self._mask_wrapper(masked)
        return masked

    def _final_length(self, text: str) -> int:
        if self._final_length_fn is not None:
            return self._final_length_fn(text)
        return len(text)

    def _final_utf16_units(self, text: str) -> int:
        if self._final_utf16_units_fn is not None:
            return self._final_utf16_units_fn(text)
        return len(text.encode("utf-16-le")) // 2

    @property
    def extra_token_pattern(self) -> re.Pattern[str] | None:
        if self._temp_extra_token is not None:
            return self._temp_extra_token
        if self.token_mode == "semantic" and self.semantic_prefix != "VK":
            return _semantic_pattern(self.semantic_prefix)
        return None

    def _collision_in(self, text: str) -> bool:
        if not text:
            return False
        if self.prefix in text:
            return True
        if self.token_mode == "semantic":
            marker = f"{self.semantic_prefix}_{_semantic_scope(self.keyset_id)}_"
            if marker in text:
                return True
        return False

    def reset_pending(self) -> None:
        if len(self.entries) == self._initial_count:
            return
        removed = self.entries[self._initial_count :]
        del self.entries[self._initial_count :]
        for entry in removed:
            if entry.data_type == "text":
                self.ordinals.pop(entry.original, None)
            else:
                self._typed_ordinals.pop((entry.data_type, entry.original), None)

    def _format_token(self, kind: str | None, ordinal: int) -> str:
        if self.token_mode == "semantic":
            return _semantic_token(
                self.keyset_id, kind, ordinal, prefix=self.semantic_prefix
            )
        return f"{self.prefix}{ordinal}]]"

    def ordinal(
        self,
        original: str,
        *,
        kind: str | None = None,
        data_type: EntryDataType = "text",
        token: str | None = None,
        transform: dict | None = None,
    ) -> int:
        if data_type == "text":
            existing = self.ordinals.get(original)
            if existing is not None:
                return existing
            num = len(self.entries) + 1
            emitted = (
                token
                if token is not None
                else (
                    self._format_token(kind, num)
                    if self.token_mode in ("key", "semantic")
                    else None
                )
            )
            entry = KeysetEntry(
                ordinal=num,
                original=original,
                kind=kind,
                data_type="text",
                token=emitted,
                transform=transform,
            )
            self.entries.append(entry)
            self.ordinals[original] = num
            return num
        key = (data_type, original)
        existing = self._typed_ordinals.get(key)
        if existing is not None:
            return existing
        num = len(self.entries) + 1
        entry = KeysetEntry(
            ordinal=num,
            original=original,
            kind=kind,
            data_type=data_type,
            token=token,
            transform=transform,
        )
        self.entries.append(entry)
        self._typed_ordinals[key] = num
        return num

    def token(self, original: str, *, kind: str | None = None) -> str:
        if self._is_redactor:
            if self._redact_style == "label":
                if self._redact_label is not None:
                    return self._redact_label
                tag = (kind or "REDACTED").strip().upper() or "REDACTED"
                return f"[{tag}]"
            return _length_mask(
                original, preserve_newlines=self.preserve_newlines, width=self.width
            )
        if self.token_mode == "length":
            return _length_mask(
                original, preserve_newlines=self.preserve_newlines, width=self.width
            )
        num = self.ordinal(original, kind=kind)
        stored = self.entries[num - 1].token
        if stored is not None:
            return stored
        return self._format_token(kind, num)

    def _matched_spans(
        self, text: str, whole: bool, context: str = "", suffix: str = ""
    ) -> list[tuple[int, int, str]]:
        if not text:
            return []
        if (context or suffix) and not (whole or self.whole):
            # Label rules need the field name; only spans inside the value are kept.
            start, stop = len(context), len(context) + len(text)
            return [
                (max(begin, start) - start, min(end, stop) - start, kind)
                for begin, end, kind in self._matched_spans(
                    context + text + suffix, False
                )
                if end > start and begin < stop
            ]
        if self._session is None and self._collision_in(text):
            raise ValueError(
                "An input text unit contains the newly generated token prefix"
            )
        if whole or self.whole:
            return [(0, len(text), "ALL")] if text else []
        if self.document_values is None:
            matches = detect(
                text,
                dictionary=self.dictionary,
                nouns=self.nouns,
                numbers=self.numbers,
                policy=self.policy,
                detector=self.detector,
                allowlist=self.allowlist,
            )
            return [(match.start, match.end, match.kind) for match in matches]

        # For document adapters, collect custom detector spans (both policy.detectors
        # and explicit detector=) before allowlist filtering so merge priority and
        # allowlist semantics match detect(), while NUMBER-overlapped custom spans
        # still enter document_values.
        policy_allow = self.policy.allowlist if self.policy is not None else None
        base_policy = (
            replace(self.policy, detectors=(), allowlist=None)
            if self.policy is not None
            and (self.policy.detectors or self.policy.allowlist is not None)
            else self.policy
        )
        matches = detect(
            text,
            dictionary=self.dictionary,
            nouns=self.nouns,
            numbers=self.numbers,
            policy=base_policy,
            detector=None,
            allowlist=None,
        )
        custom = []
        kinds = self.policy.kinds if self.policy is not None else None
        if kinds is None or kinds:
            if self.policy is not None and self.policy.detectors:
                for extra in self.policy.detectors:
                    custom.extend(_detect_custom(text, extra, kinds))
            if self.detector is not None:
                custom.extend(_detect_custom(text, self.detector, kinds))
        if custom:
            custom.sort(key=lambda hit: hit.start)
            matches = _merge_matches(
                [*matches, *custom], self.policy.priority if self.policy else None
            )
        if policy_allow is not None or self.allowlist is not None:
            matches = [
                hit
                for hit in matches
                if not (
                    (
                        policy_allow is not None
                        and policy_allow.allows(text[hit.start : hit.end], hit.kind)
                    )
                    or (
                        self.allowlist is not None
                        and self.allowlist.allows(text[hit.start : hit.end], hit.kind)
                    )
                )
            ]
        index = 0
        for match in matches:
            while index < len(custom) and custom[index].end <= match.start:
                index += 1
            if match.kind != "NUMBER" or (
                index < len(custom) and custom[index].start < match.end
            ):
                self.document_values.add(text[match.start : match.end])
        return [(match.start, match.end, match.kind) for match in matches]

    def spans(self, text: str, whole: bool) -> list[tuple[int, int]]:
        return [(start, end) for start, end, _ in self._matched_spans(text, whole)]

    def edits(
        self,
        text: str,
        whole: bool,
        context: str = "",
        suffix: str = "",
        label: tuple[str, str] | None = None,
    ) -> list[TextEdit]:
        return [
            (start, end, self.token(text[start:end], kind=kind))
            for start, end, kind in self._matched_spans(text, whole, context, suffix)
        ]

    def save(self, store: KeysetWriter) -> None:
        if self._session is not None:
            self._session._commit_veiler(self)
            return
        record = KeysetRecord(
            keyset_id=self.keyset_id,
            entries=tuple(self.entries),
            token_mode=self.token_mode,
            token_prefix=self.semantic_prefix,
        )
        _save_typed_record(store, record)


def _repeat_all(mode: str, repeat_all: bool) -> bool:
    if type(repeat_all) is not bool:
        raise ValueError("repeat_all must be a boolean")
    if repeat_all and mode != "all":
        raise ValueError("repeat_all requires mode='all'")
    return repeat_all


def _extract_session(store: KeysetWriter) -> VeilSession | None:
    if getattr(store, "_is_veil_session", False):
        return store  # type: ignore[return-value]
    return None


def veil(
    text: str,
    store: KeysetWriter,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    mode: MaskMode = "detect",
    token_mode: TokenMode | None = None,
    token_profile: TokenProfile | None = None,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
) -> VeiledText:
    """Veil selected text with scoped tokens, semantic tokens, or same-length masks."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    session = _extract_session(store)
    pseudonymizer = _Pseudonymizer(
        text,
        dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        whole=_whole_mode(mode),
        token_mode=token_mode,
        token_profile=token_profile,
        preserve_newlines=preserve_newlines,
        width=width,
        detector=detector,
        allowlist=allowlist,
        session=session,
    )
    edits = pseudonymizer.edits(text, False)
    return _save_text_edits(text, edits, pseudonymizer, store)


def redact(
    text: str,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    mode: MaskMode = "detect",
    style: RedactStyle = "length",
    label: str | None = None,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
) -> str:
    """One-way mask text without creating or writing a keyset store."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    redactor = _Pseudonymizer(
        text,
        dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        whole=_whole_mode(mode),
        token_mode="length",
        preserve_newlines=preserve_newlines,
        width=width,
        redact_style=style,
        redact_label=label,
        detector=detector,
        allowlist=allowlist,
    )
    return apply_edits(text, redactor.edits(text, False))


def _save_text_edits(
    text: str, edits: list[TextEdit], veiler: _Pseudonymizer, store: KeysetWriter
) -> VeiledText:
    masked = apply_edits(text, edits)
    if veiler.token_mode == "length":
        _save_length_text(
            text,
            masked,
            edits,
            veiler.keyset_id,
            store,
            preserve_newlines=veiler.preserve_newlines,
            width=veiler.width,
        )
    else:
        veiler.save(store)
    return VeiledText(masked, veiler.keyset_id)


def _veil_file(
    data: bytes,
    store: KeysetWriter,
    rewrite: Callable[[bytes, EditText], bytes],
    veiler: _Pseudonymizer,
    *,
    kind: str,
    surface_report: SurfaceReport | None = None,
) -> VeiledFile:
    session = _extract_session(store)
    if session is not None and veiler._session is None:
        if veiler.token_mode == "length":
            raise ValueError("Shared VeilSession does not support token_mode='length'")
        veiler._session = session
        session._bind_veiler(veiler, "")
    if veiler.token_mode == "length":
        _require_file_snapshot(store)
        data = _prepare_length_document(data)
    if kind in {"docx", "hwpx", "xlsx", "pptx"}:
        from .documents._office_values import protect

        masked = protect(data, kind, rewrite, veiler)
    else:
        masked = rewrite(data, veiler.edits)
    if veiler.token_mode == "length":
        _save_length_document(data, masked, veiler.keyset_id, store, kind)
    else:
        veiler.save(store)
    return VeiledFile(masked, veiler.keyset_id, surface_report=surface_report)


def _redact_file(
    data: bytes,
    rewrite: Callable[[bytes, EditText], bytes],
    redactor: _Pseudonymizer,
    *,
    kind: str,
) -> bytes:
    """Run full document masking & residual checks without persisting any keyset."""
    data = _prepare_length_document(data)
    if kind in {"docx", "hwpx", "xlsx", "pptx"}:
        from .documents._office_values import protect

        return protect(data, kind, rewrite, redactor)
    return rewrite(data, redactor.edits)
