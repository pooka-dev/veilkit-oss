"""Convert text to scoped placeholders and restore them from a keyset."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import uuid4

from ._detection import DictionaryMatcher, _uses_numbers, _validate_options, detect
from ._keyset_store import _KEYSET_ID, KeysetStore
from ._policy import DetectionPolicy, MaskMode, _check_policy, _whole_mode

TextEdit = tuple[int, int, str]
EditText = Callable[[str, bool], list[TextEdit]]


@dataclass(frozen=True, slots=True)
class PseudonymizedText:
    """Text with placeholders and the identifier needed to restore them."""

    text: str = field(repr=False)
    keyset_id: str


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


def _token_prefix(keyset_id: str) -> str:
    return f"[[veilkit:{keyset_id}:"


def _xlsx_cell_value_prefix(keyset_id: str) -> str:
    # A regular original cannot contain the token prefix of its own keyset.
    return "\x00" + _token_prefix(keyset_id) + "xlsx-cell-v1:"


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
    ) -> None:
        _validate_options(nouns, numbers)
        _check_policy(policy)
        self.keyset_id = uuid4().hex
        self.prefix = _token_prefix(self.keyset_id)
        while self.prefix in text:
            self.keyset_id = uuid4().hex
            self.prefix = _token_prefix(self.keyset_id)
        self.ordinals: dict[str, int] = {}
        self.dictionary = dictionary
        self.nouns = nouns
        self.numbers = _uses_numbers(numbers, policy)
        self.policy = policy
        self.whole = whole

    def ordinal(self, original: str) -> int:
        return self.ordinals.setdefault(original, len(self.ordinals) + 1)

    def token(self, original: str) -> str:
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
        )
        return [(match.start, match.end) for match in matches]

    def edits(self, text: str, whole: bool) -> list[TextEdit]:
        return [
            (start, end, self.token(text[start:end])) for start, end in self.spans(text, whole)
        ]

    def save(self, store: KeysetStore) -> None:
        store._save(self.keyset_id, tuple(self.ordinals))


def apply_edits(text: str, edits: list[TextEdit]) -> str:
    parts: list[str] = []
    end = 0
    for start, stop, replacement in edits:
        parts.extend((text[end:start], replacement))
        end = stop
    parts.append(text[end:])
    return "".join(parts)


def veil(
    text: str,
    store: KeysetStore,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
    mode: MaskMode = "pii",
) -> PseudonymizedText:
    """Veil detected spans or the entire input and persist their originals."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    pseudonymizer = _Pseudonymizer(
        text,
        dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        whole=_whole_mode(mode),
    )
    result = PseudonymizedText(
        apply_edits(text, pseudonymizer.edits(text, False)), pseudonymizer.keyset_id
    )
    pseudonymizer.save(store)
    return result


def _load_keyset(keyset_id: str, store: KeysetStore) -> dict[str, str]:
    if not isinstance(keyset_id, str) or _KEYSET_ID.fullmatch(keyset_id) is None:
        raise ValueError(
            "keyset_id must be a 32-character lowercase hexadecimal string"
        )
    return store._load(keyset_id)


def _restoration_edits(keyset_id: str, by_ordinal: dict[str, str]) -> EditText:
    prefix = re.escape(_token_prefix(keyset_id))
    tokens = re.compile(prefix + r"([1-9][0-9]*)\]\]")
    cell_prefix = _xlsx_cell_value_prefix(keyset_id)

    def edits(text: str, _whole: bool) -> list[TextEdit]:
        return [
            (match.start(), match.end(), original)
            for match in tokens.finditer(text)
            if (original := by_ordinal.get(match[1])) is not None
            and not original.startswith(cell_prefix)
        ]

    return edits


def _restorer(keyset_id: str, store: KeysetStore) -> EditText:
    return _restoration_edits(keyset_id, _load_keyset(keyset_id, store))


def unveil(text: str, keyset_id: str, store: KeysetStore) -> str:
    """Restore exact tokens from the selected keyset in a single pass."""
    return apply_edits(text, _restorer(keyset_id, store)(text, False))


def _trace_restoration(text: str, edits: list[TextEdit]) -> RestoredText:
    spans = []
    shift = 0
    for start, end, original in edits:
        restored_start = start + shift
        restored_end = restored_start + len(original)
        spans.append(RestoredSpan(restored_start, restored_end, original))
        shift = restored_end - end
    return RestoredText(apply_edits(text, edits), tuple(spans))


def unveil_with_spans(text: str, keyset_id: str, store: KeysetStore) -> RestoredText:
    """Restore exact tokens and record spans in the resulting string."""
    return _trace_restoration(text, _restorer(keyset_id, store)(text, False))


pseudonymize = veil
restore = unveil
restore_with_spans = unveil_with_spans
