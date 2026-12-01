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
    name = "kr_financial.tsv" if region == "KR" else "en_financial.tsv"
    terms: dict[str, dict[str, bool]] = {}
    with files(__package__).joinpath(name).open(encoding="utf-8", newline="") as data:
        for row in csv.DictReader(data, delimiter="\t"):
            if row["region"] != region:
                continue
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
_ENGLISH_WORD = re.compile(r"[^\W_]+")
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
_KR_CUE_BEFORE = 24
_KR_CUE_AFTER = 8
_KR_PARTICLE_LOOKAHEAD = 4
_KR_SIMPLE_CONTEXT = re.compile(r"[\x00-\x7f가-힣]*")


def may_contain_kr_cue_near(text: str, start: int, end: int, category: str) -> bool:
    for left, right in (
        (max(0, start - _KR_CUE_BEFORE), start),
        (end, min(len(text), end + _KR_CUE_AFTER + _KR_PARTICLE_LOOKAHEAD)),
    ):
        # Outside ASCII and composed Hangul, word-by-word normalization can
        # differ from normalizing the window, so defer to the existing lookup.
        if not _KR_SIMPLE_CONTEXT.fullmatch(text, left, right) or may_contain(
            _normalize(text[left:right]), category, region="KR"
        ):
            return True
    return False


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
    """Find normalized context terms in a bounded window around a value."""
    lexicon = _terms(region)
    if not lexicon:
        return []
    result = []
    before, after, word_limit = (
        (_KR_CUE_BEFORE, _KR_CUE_AFTER, 3) if region == "KR" else (38, 38, 6)
    )
    context_left = max(0, start - before)
    context_right = min(len(text), end + after)
    word_pattern, joiners = _WORD, _JOIN
    if region != "KR":
        word_pattern, joiners = _ENGLISH_WORD, _JOIN + "&-.'’"
        for separator in ("\n", "\r", ";", "；", "|"):
            context_left = max(
                context_left, text.rfind(separator, context_left, start) + 1
            )
            if (boundary := text.find(separator, end, context_right)) != -1:
                context_right = boundary
    for left, right in ((context_left, start), (end, context_right)):
        # Read a possible particle after the right edge without widening the name window.
        limit = (
            min(len(text), right + _KR_PARTICLE_LOOKAHEAD)
            if left == end and region == "KR"
            else right
        )
        words = list(word_pattern.finditer(text, left, limit))
        for index, first in enumerate(words):
            if (
                first.start() == left
                and left not in (0, end)
                and text[left - 1].isalpha()
            ):
                continue
            term = ""
            previous = first.start()
            for last in words[index : index + word_limit]:
                if text[previous : last.start()].strip(joiners):
                    break
                previous = last.end()
                # The number edge ends a word even when the institution touches it.
                if (
                    previous == limit
                    and limit not in (len(text), start)
                    and text[limit].isalpha()
                ):
                    continue
                stem = last[0]
                normalized_term = term + _normalize(stem)
                has_particle = region == "KR" and stem.endswith(_PARTICLES)
                for category in categories:
                    options = lexicon.get(category, {})
                    cut = 0
                    key = normalized_term
                    if has_particle and key not in options:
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
                term = normalized_term
    return result
