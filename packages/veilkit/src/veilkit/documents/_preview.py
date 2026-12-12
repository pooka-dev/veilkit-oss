"""Read-only matches in the text units exposed by document adapters."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial

from .._custom_rules import Allowlist
from .._detection import (
    Detector,
    DictionaryMatcher,
    Match,
    _check_builtins,
    _validate_options,
    detect,
)
from .._policy import Policy, _check_policy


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
    policy: Policy | None,
    detector: Detector | None,
    allowlist: Allowlist | None = None,
) -> Callable[[str], list[Match]]:
    _validate_options(nouns, numbers)
    _check_policy(policy)
    _check_builtins(nouns, numbers, policy)
    return partial(
        detect,
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
        allowlist=allowlist,
    )


def preview_units(
    units: Iterable[tuple[str, str, str]], detector: Callable[[str], list[Match]]
) -> tuple[TextMatch, ...]:
    return tuple(
        TextMatch(part, unit, match.start, match.end, match.kind)
        for part, unit, text in units
        for match in detector(text)
    )


def labeled_matches(
    detector: Callable[[str], list[Match]], text: str, context: str, suffix: str = ""
) -> list[Match]:
    """Detect a field value next to its name and keep the spans inside the value."""
    start, stop = len(context), len(context) + len(text)
    return [
        Match(max(match.start, start) - start, min(match.end, stop) - start, match.kind)
        for match in detector(context + text + suffix)
        if match.end > start and match.start < stop
    ]


class UnitRecorder:
    """Record the value units an adapter would detect, in rewrite order."""

    _session = None
    _is_redactor = True
    token_mode = "length"

    def __init__(self) -> None:
        self.units: list[tuple[str, str, str, tuple[str, str] | None]] = []

    def edits(
        self,
        text: str,
        whole: bool,
        context: str = "",
        suffix: str = "",
        label: tuple[str, str] | None = None,
    ) -> list:
        if text:
            self.units.append((context, text, suffix, label))
        return []
