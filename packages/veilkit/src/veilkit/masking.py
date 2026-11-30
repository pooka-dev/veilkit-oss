"""Turn sensitive spans into scoped tokens and save their original values."""

from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import uuid4

from ._detection import (
    Detector, DictionaryMatcher, _detect_custom, _merge_matches, _uses_numbers,
    _validate_options, detect,
)
from ._edits import EditText, TextEdit, apply_edits
from ._keyset_store import KeysetWriter, _require_file_snapshot
from ._length import (
    _length_mask,
    _prepare_length_document,
    _save_length_document,
    _save_length_text,
)
from ._policy import DetectionPolicy, MaskMode, _check_policy, _whole_mode
from ._tokens import TokenMode, _token_prefix, _validate_token_mode

__all__ = ["PseudonymizedFile", "PseudonymizedText", "veil"]


@dataclass(frozen=True, slots=True)
class PseudonymizedText:
    """Text with placeholders and the identifier needed to restore them."""

    text: str = field(repr=False)
    keyset_id: str


@dataclass(frozen=True, slots=True)
class PseudonymizedFile:
    """An output artifact and the keyset identifier required to restore it."""

    data: bytes = field(repr=False)
    keyset_id: str


class _Pseudonymizer:
    def __init__(
        self,
        text: str = "",
        dictionary: DictionaryMatcher | None = None,
        *,
        nouns: bool = False,
        numbers: bool = False,
        policy: DetectionPolicy | None = None,
        whole: bool = False,
        token_mode: TokenMode = "key",
        detector: Detector | None = None,
    ) -> None:
        _validate_options(nouns, numbers)
        _check_policy(policy)
        _validate_token_mode(token_mode)
        self.keyset_id = uuid4().hex
        self.prefix = _token_prefix(self.keyset_id)
        while self.prefix in text:
            self.keyset_id = uuid4().hex
            self.prefix = _token_prefix(self.keyset_id)
        self.document_values: set[str] | None = None
        self.ordinals: dict[str, int] = {}
        self.dictionary = dictionary
        self.detector = detector
        self.nouns = nouns
        self.numbers = _uses_numbers(numbers, policy)
        self.policy = policy
        self.whole = whole
        self.token_mode = token_mode

    def ordinal(self, original: str) -> int:
        return self.ordinals.setdefault(original, len(self.ordinals) + 1)

    def token(self, original: str) -> str:
        if self.token_mode == "length":
            return _length_mask(original)
        return f"{self.prefix}{self.ordinal(original)}]]"

    def spans(self, text: str, whole: bool) -> list[tuple[int, int]]:
        if self.prefix in text:
            raise ValueError(
                "An input text unit contains the newly generated token prefix"
            )
        if whole or self.whole:
            return [(0, len(text))] if text else []
        matches = detect(
            text,
            dictionary=self.dictionary,
            nouns=self.nouns,
            numbers=self.numbers,
            policy=self.policy,
            detector=self.detector if self.document_values is None else None,
        )
        if self.document_values is not None:
            custom = []
            if self.detector is not None and not (self.policy and self.policy.kinds == frozenset()):
                custom = _detect_custom(text, self.detector, self.policy.kinds if self.policy else None)
                matches = _merge_matches([*matches, *custom])
            # Scoped numeric selection has no identity semantics. A custom
            # identity span may overlap NUMBER and lose its public kind.
            index = 0
            for match in matches:
                while index < len(custom) and custom[index].end <= match.start:
                    index += 1
                if match.kind != "NUMBER" or (index < len(custom) and custom[index].start < match.end):
                    self.document_values.add(text[match.start:match.end])
        return [(match.start, match.end) for match in matches]

    def edits(self, text: str, whole: bool) -> list[TextEdit]:
        return [
            (start, end, self.token(text[start:end]))
            for start, end in self.spans(text, whole)
        ]

    def save(self, store: KeysetWriter) -> None:
        store._save(self.keyset_id, tuple(self.ordinals))


def veil(
    text: str,
    store: KeysetWriter,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
    mode: MaskMode = "pii",
    token_mode: TokenMode = "key",
    detector: Detector | None = None,
) -> PseudonymizedText:
    """Veil selected text with scoped tokens or same-length masks."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    pseudonymizer = _Pseudonymizer(
        text,
        dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        whole=_whole_mode(mode),
        token_mode=token_mode,
        detector=detector,
    )
    edits = pseudonymizer.edits(text, False)
    return _save_text_edits(text, edits, pseudonymizer, store)


def _save_text_edits(
    text: str, edits: list[TextEdit], veiler: _Pseudonymizer, store: KeysetWriter
) -> PseudonymizedText:
    masked = apply_edits(text, edits)
    if veiler.token_mode == "length":
        _save_length_text(text, masked, edits, veiler.keyset_id, store)
    else:
        veiler.save(store)
    return PseudonymizedText(masked, veiler.keyset_id)


def _veil_file(
    data: bytes,
    store: KeysetWriter,
    rewrite: Callable[[bytes, EditText], bytes],
    veiler: _Pseudonymizer,
    *,
    kind: str,
) -> PseudonymizedFile:
    if veiler.token_mode == "length":
        _require_file_snapshot(store)
        data = _prepare_length_document(data)
    if kind in {"docx", "hwpx", "xlsx"}:
        from .documents._office_values import protect

        masked = protect(data, kind, rewrite, veiler)
    else:
        masked = rewrite(data, veiler.edits)
    if veiler.token_mode == "length":
        _save_length_document(data, masked, veiler.keyset_id, store, kind)
    else:
        veiler.save(store)
    return PseudonymizedFile(masked, veiler.keyset_id)
