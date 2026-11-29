"""Turn sensitive spans into scoped tokens and save their original values."""

from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import uuid4

from ._detection import DictionaryMatcher, _uses_numbers, _validate_options, detect
from ._edits import EditText, TextEdit, apply_edits
from ._keyset_store import KeysetStore
from ._policy import DetectionPolicy, MaskMode, _check_policy, _whole_mode
from ._tokens import _token_prefix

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
            (start, end, self.token(text[start:end]))
            for start, end in self.spans(text, whole)
        ]

    def save(self, store: KeysetStore) -> None:
        store._save(self.keyset_id, tuple(self.ordinals))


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


def _veil_file(
    store: KeysetStore, rewrite: Callable[[EditText], bytes], veiler: _Pseudonymizer
) -> PseudonymizedFile:
    data = rewrite(veiler.edits)
    veiler.save(store)
    return PseudonymizedFile(data, veiler.keyset_id)
