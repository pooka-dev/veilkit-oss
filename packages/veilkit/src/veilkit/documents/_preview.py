"""Read-only matches in the text units exposed by document adapters."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial

from .._detection import (
    Detector,
    DictionaryMatcher,
    PiiMatch,
    _validate_options,
    detect,
)
from .._policy import DetectionPolicy, _check_policy


@dataclass(frozen=True, slots=True)
class TextMatch:
    """A detected category and half-open offsets in one document text unit."""

    part: str
    unit: str
    start: int
    end: int
    kind: str


def document_detector(
    *,
    dictionary: DictionaryMatcher | None,
    nouns: bool,
    numbers: bool,
    policy: DetectionPolicy | None,
    detector: Detector | None,
) -> Callable[[str], list[PiiMatch]]:
    _validate_options(nouns, numbers)
    _check_policy(policy)
    return partial(
        detect,
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
    )


def preview_units(
    units: Iterable[tuple[str, str, str]], detector: Callable[[str], list[PiiMatch]]
) -> tuple[TextMatch, ...]:
    return tuple(
        TextMatch(part, unit, match.start, match.end, match.kind)
        for part, unit, text in units
        for match in detector(text)
    )
