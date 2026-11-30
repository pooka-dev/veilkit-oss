"""Packaged context terms for the built-in rules."""

import csv
import re
import unicodedata
from dataclasses import dataclass
from functools import cache
from importlib.resources import files


def legacy_context_patterns() -> dict[str, re.Pattern[str]]:
    """Preserve substring matching for the original account and passport cues."""
    terms: dict[str, list[str]] = {}
    with (
        files(__package__)
        .joinpath("generic.tsv")
        .open(encoding="utf-8", newline="") as data
    ):
        for row in csv.DictReader(data, delimiter="\t"):
            terms.setdefault(row["category"], []).append(re.escape(row["term"]))
    return {
        category: re.compile("|".join(cues), re.IGNORECASE)
        for category, cues in terms.items()
    }


def _normalize(value: str) -> str:
    return (
        unicodedata.normalize("NFKC", value)
        .casefold()
        .replace(" ", "")
        .replace("\t", "")
    )


@cache
def _terms(region: str) -> dict[str, dict[str, bool]]:
    if region != "KR":
        return {}
    terms: dict[str, dict[str, bool]] = {}
    with (
        files(__package__)
        .joinpath("kr_financial.tsv")
        .open(encoding="utf-8", newline="") as data
    ):
        for row in csv.DictReader(data, delimiter="\t"):
            terms.setdefault(row["category"], {})[_normalize(row["term"])] = (
                row["strength"] == "strong"
            )
    return terms


@cache
def _prefixes(region: str, category: str) -> re.Pattern[str] | None:
    prefixes = {term[:2] for term in _terms(region).get(category, {})}
    if not prefixes:
        return None
    return re.compile("|".join(re.escape(prefix) for prefix in sorted(prefixes)))


def context_haystack(text: str) -> str:
    return _normalize(text)


def may_contain(normalized: str, category: str, *, region: str) -> bool:
    prefix = _prefixes(region, category)
    # This is only a document-level filter. The short lookup returns exact original offsets.
    return prefix is not None and prefix.search(normalized) is not None


_WORD = re.compile(r"[^\W\d_]+")
_PARTICLES = (
    "으로부터",
    "한테서",
    "에서",
    "으로",
    "에게",
    "까지",
    "부터",
    "한테",
    "하고",
    "로",
    "에",
    "은",
    "는",
    "을",
    "를",
    "와",
    "과",
    "도",
    "의",
    "만",
    "랑",
)
_JOIN = " \t"


@dataclass(frozen=True, slots=True)
class Cue:
    start: int
    end: int
    strong: bool


def near(
    text: str,
    start: int,
    end: int,
    categories: tuple[str, ...],
    *,
    region: str,
) -> list[tuple[str, Cue]]:
    """Find normalized context terms in the 24 characters before and eight after a value."""
    lexicon = _terms(region)
    if not lexicon:
        return []
    result = []
    for left, right in ((max(0, start - 24), start), (end, min(len(text), end + 8))):
        # Read a possible particle after the right edge without widening the name window.
        limit = min(len(text), right + 4) if left == end else right
        words = list(_WORD.finditer(text, left, limit))
        for index, first in enumerate(words):
            if (
                first.start() == left
                and left not in (0, end)
                and text[left - 1].isalpha()
            ):
                continue
            term = ""
            previous = first.start()
            for last in words[index : index + 3]:
                if text[previous : last.start()].strip(_JOIN):
                    break
                previous = last.end()
                # The number edge ends a word even when the institution touches it.
                if (
                    previous == limit
                    and limit not in (len(text), start)
                    and text[limit].isalpha()
                ):
                    continue
                for category in categories:
                    options = lexicon.get(category, {})
                    stem = last[0]
                    cut = 0
                    key = term + _normalize(stem)
                    if key not in options:
                        for particle in _PARTICLES:
                            if (
                                stem.endswith(particle)
                                and (base := term + _normalize(stem[: -len(particle)]))
                                in options
                            ):
                                key, cut = base, len(particle)
                                break
                    if key in options and previous - cut <= right:
                        result.append(
                            (category, Cue(first.start(), previous - cut, options[key]))
                        )
                term += _normalize(last[0])
    return result
