"""Detect structured PII using rules adapted from POOKA's privacy pipeline."""

import calendar
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from ._fields import FIELD_KINDS, field_matches
from ._internet import ipv6_addresses, mailboxes
from ._korean import tokenize as _tokenize_korean
from ._lexicons import legacy_context_patterns
from ._policy import (
    _KOREAN_PROSE_KINDS,
    DetectionPolicy,
    MaskMode,
    _check_policy,
    _whole_mode,
)
from ._regions import _luhn, regional_matches
from ._words import word_matches


@dataclass(frozen=True, slots=True)
class PiiMatch:
    """Offsets into the input string and the detection category."""

    start: int
    end: int
    kind: str


Detector = Callable[[str], Iterable[PiiMatch]]


class DictionaryMatcher:
    """Reuse an opt-in, case-sensitive automaton of literal sensitive terms."""

    def __init__(self, terms: Iterable[str]) -> None:
        if isinstance(terms, (str, bytes)):
            raise TypeError("Supply an iterable of nonempty dictionary terms")
        try:
            import ahocorasick
        except ImportError:
            raise ImportError(
                "Install veilkit[dictionary] for literal dictionary matching"
            ) from None
        automaton = ahocorasick.Automaton()
        for term in terms:
            if not isinstance(term, str) or not term:
                raise ValueError("Dictionary terms must be nonempty strings")
            automaton.add_word(term, len(term))
        automaton.make_automaton()
        self._automaton = automaton

    def _matches(self, text: str) -> Iterator[PiiMatch]:
        if self._automaton:
            for end, length in self._automaton.iter(text):
                yield PiiMatch(end + 1 - length, end + 1, "DICTIONARY")


_RRN = re.compile(
    r"(?<!\d)(?<!\d-)([0-9]{2})([0-9]{2})([0-9]{2})[ \t]?-?[ \t]?([1-8])[0-9]{6}(?!\d)"
)
_BIZNO = re.compile(r"(?<!\d)([0-9]{3})-([0-9]{2})-([0-9]{5})(?!\d)")
_COMPACT_CARD = re.compile(r"(?<!\d)[0-9]{13,19}(?!\d)")
_GROUPED_CARD = re.compile(
    r"(?<!\d)[0-9]{4}([ -])(?:[0-9]{4}\1[0-9]{4}\1[0-9]{4}|[0-9]{6}\1[0-9]{4,5})(?!\d)"
)
_GROUPED_19_DIGIT_CARD = re.compile(
    r"(?<!\d)[0-9]{4}([ -])[0-9]{4}\1[0-9]{4}\1[0-9]{4}\1[0-9]{3}(?!\d)"
)
_MOBILE = re.compile(
    r"(?<![\d+])(?:\+82[-. \t]?|0)1[016789][-. \t]?[0-9]{3,4}[-. \t]?[0-9]{4}(?!\d)"
)
_AREA_CODE = r"(?:2|[3-6][1-5])"
_LANDLINE = re.compile(
    rf"(?<![\d+])(?:(?:\+82[-. \t]?|0){_AREA_CODE}"
    rf"|\(0{_AREA_CODE}\)|\+82[-. \t]?\(0?{_AREA_CODE}\))"
    r"[-. \t]?[0-9]{3,4}[-. \t]?[0-9]{4}(?!\d)"
)
_ACCOUNT = re.compile(
    r"(?<!\d)(?:[0-9]{2,6}-[0-9]{2,6}-[0-9]{2,8}(?:-[0-9]{1,6})?|[0-9]{10,14})(?!\d)"
)
_PASSPORT = re.compile(
    r"(?<![A-Z0-9])[MSROD](?:[0-9]{8}|[0-9]{3}[A-Z][0-9]{4})(?![A-Z0-9])"
)
_IPV4 = re.compile(
    r"(?<![\d.])(?<!::)(?:(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\.){3}"
    r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])(?!\d|\.[0-9])"
)
_CONTEXT_PATTERNS = legacy_context_patterns()
_ACCOUNT_KEYWORDS = _CONTEXT_PATTERNS["account_hint"]
_PASSPORT_KEYWORDS = _CONTEXT_PATTERNS["passport_hint"]
_KEYWORD_WINDOW = 24


def _valid_rrn(_text: str, match: re.Match[str]) -> bool:
    year, month, day, code = map(int, match.groups())
    century = 1900 if code in (1, 2, 5, 6) else 2000
    # Recently issued numbers can have randomized trailing digits.
    return (
        1 <= month <= 12 and 1 <= day <= calendar.monthrange(century + year, month)[1]
    )


def _valid_business_number(_text: str, match: re.Match[str]) -> bool:
    digits = [int(digit) for digit in "".join(match.groups())]
    weights = (1, 3, 7, 1, 3, 7, 1, 3, 5)
    total = sum(
        digit * weight for digit, weight in zip(digits[:9], weights, strict=True)
    )
    total += (digits[8] * 5) // 10
    return -total % 10 == digits[9]


def _valid_card(_text: str, match: re.Match[str]) -> bool:
    return _luhn(re.sub(r"\D", "", match[0]))


def _near_keyword(text: str, start: int, keywords: re.Pattern[str]) -> bool:
    return keywords.search(text[max(0, start - _KEYWORD_WINDOW) : start]) is not None


def _valid_account(text: str, match: re.Match[str]) -> bool:
    return _near_keyword(text, match.start(), _ACCOUNT_KEYWORDS)


def _valid_passport(text: str, match: re.Match[str]) -> bool:
    return _near_keyword(text, match.start(), _PASSPORT_KEYWORDS)


def _plain_ipv4(text: str, match: re.Match[str]) -> bool:
    start = match.start()
    if not start or text[start - 1] != ":":
        return True
    prefix = start - 1
    while prefix and text[prefix - 1] in "0123456789abcdefABCDEF":
        prefix -= 1
    return not prefix or text[prefix - 1] != ":"


_RULES = (
    ("RRN", _RRN, _valid_rrn),
    ("BIZNO", _BIZNO, _valid_business_number),
    ("CARD", _COMPACT_CARD, _valid_card),
    ("CARD", _GROUPED_CARD, _valid_card),
    ("CARD", _GROUPED_19_DIGIT_CARD, _valid_card),
    ("PHONE", _MOBILE, None),
    ("PHONE", _LANDLINE, None),
    ("ACCOUNT", _ACCOUNT, _valid_account),
    ("PASSPORT", _PASSPORT, _valid_passport),
    ("IP", _IPV4, _plain_ipv4),
)
_PRIORITY = {kind: index for index, (kind, _, _) in enumerate(_RULES, start=1)}
_PRIORITY["EMAIL"] = 0
_PRIORITY.update(
    (kind, -index)
    for index, kind in enumerate(
        (
            "IBAN", "US_SSN", "UK_NINO", "UK_NHS_NUMBER", "CA_SIN", "AU_TFN",
            "IE_PPSN", "ES_DNI", "ES_NIE",
        ),
        start=1,
    )
)
_FIELD_PRIORITY = len(_RULES)
_PRIORITY.update(
    (kind, _FIELD_PRIORITY + offset)
    for offset, kind in enumerate(
        ("DICTIONARY", "NUMBER", "PROPER_NOUN", "NOUN", "WORD"), start=1
    )
)
_Rule = tuple[str, re.Pattern[str], Callable[[str, re.Match[str]], bool] | None]
_GLOBAL_RULE_KINDS = frozenset({"EMAIL", "CARD", "IP"})
_ASCII_DIGIT = re.compile(r"[0-9]")
_EXPONENT = r"[eE][+＋\-−－]?\d+"
_NUMBER = re.compile(
    r"(?:(?<!\d)[+＋\-−－])?"
    r"(?:(?:\d{1,3}(?:[,，٬]\d{3})+(?!\d)|\d+)"
    rf"(?:[.．٫](?:\d+|(?={_EXPONENT})))?"
    rf"|(?<!\d)[.．٫]\d+)(?:{_EXPONENT})?"
)
_HANGUL = re.compile(r"[가-힣ᄀ-ᇿㄱ-ㆎ]")
_NOUN_TAGS = frozenset({"NNG", "NNP", "NNB"})
_TOKEN = re.compile(
    r"\[\[veilkit:[0-9a-f]{32}:(?:cell:)?[1-9][0-9]*\]\]"
    r"|veilkit-[0-9a-f]{32}-[1-9][0-9]*-token"
)
_NUMERIC_KINDS = frozenset(
    {"RRN", "BIZNO", "CARD", "PHONE", "ACCOUNT", "PASSPORT", "IP"}
)
_NONNUMERIC_RULES = tuple(rule for rule in _RULES if rule[0] not in _NUMERIC_KINDS)


def _card_candidates(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    # A preceding numeric field can hide a valid card during checksum verification.
    start = 0
    while (match := pattern.search(text, start)) is not None:
        yield match
        start = match.start() + 1


def _rule_candidates(
    text: str, rules: Iterable[_Rule], kinds: frozenset[str] | None = None, *, include_zone: bool = False
) -> list[PiiMatch]:
    candidates: list[PiiMatch] = []
    if kinds is None or "EMAIL" in kinds:
        candidates.extend(PiiMatch(start, end, "EMAIL") for start, end in mailboxes(text))
    if (kinds is None or "IP" in kinds) and ":" in text:
        candidates.extend(PiiMatch(start, end, "IP") for start, end in ipv6_addresses(text, include_zone=include_zone))
    for kind, pattern, validate in rules:
        matches = (
            _card_candidates(pattern, text)
            if kind == "CARD"
            else pattern.finditer(text)
        )
        for match in matches:
            if validate is None or validate(text, match):
                candidates.append(PiiMatch(*match.span(), kind))

    return candidates


def _priority(kind: str) -> tuple[int, str]:
    if kind in _PRIORITY or kind in FIELD_KINDS:
        return _PRIORITY.get(kind, _FIELD_PRIORITY), ""
    return _FIELD_PRIORITY + 6, kind


def _merge_matches(candidates: list[PiiMatch]) -> list[PiiMatch]:
    candidates.sort(key=lambda match: match.start)
    found: list[PiiMatch] = []
    for candidate in candidates:
        if not found or candidate.start >= found[-1].end:
            found.append(candidate)
            continue
        previous = found[-1]
        kind = (
            previous.kind
            if _priority(previous.kind) <= _priority(candidate.kind)
            else candidate.kind
        )
        # Mask the union to avoid leaking an overlapping suffix.
        found[-1] = PiiMatch(previous.start, max(previous.end, candidate.end), kind)
    return found


def _validate_options(nouns: bool, numbers: bool) -> None:
    if type(nouns) is not bool or type(numbers) is not bool:
        raise TypeError("nouns and numbers must be booleans")


def _uses_numbers(numbers: bool, policy: DetectionPolicy | None) -> bool:
    if policy is None:
        return numbers
    return (numbers or policy.numbers) and (
        policy.kinds is None or "NUMBER" in policy.kinds
    )


def _detect_unit(
    text: str,
    dictionary: DictionaryMatcher | None,
    nouns: bool,
    numbers: bool,
    policy: DetectionPolicy | None = None,
) -> list[PiiMatch]:
    rules = _RULES if _ASCII_DIGIT.search(text) else _NONNUMERIC_RULES
    kinds = None if policy is None else policy.kinds
    if policy is not None:
        rules = tuple(
            rule
            for rule in rules
            if ("KR" in policy.regions or rule[0] in _GLOBAL_RULE_KINDS)
            and (kinds is None or rule[0] in kinds)
        )
    candidates = _rule_candidates(text, rules, kinds, include_zone=policy is not None)
    if policy is not None:
        sensitive_fields = policy.sensitive_fields
        if sensitive_fields is None:
            sensitive_fields = "EU" in policy.regions
        candidates.extend(
            PiiMatch(*span) for span in regional_matches(text, policy.regions, kinds)
        )
        candidates.extend(
            PiiMatch(*span)
            for span in field_matches(
                text, policy.languages, policy.regions, sensitive_fields, kinds
            )
        )
        if policy.word_level != "none":
            candidates.extend(
                PiiMatch(*span)
                for span in word_matches(text, policy.languages, policy.word_level, kinds)
            )
    if dictionary is not None and (kinds is None or "DICTIONARY" in kinds):
        candidates.extend(dictionary._matches(text))
    if numbers:
        candidates.extend(
            PiiMatch(*match.span(), "NUMBER") for match in _NUMBER.finditer(text)
        )
    if nouns and (kinds is None or "NOUN" in kinds) and _HANGUL.search(text):
        candidates.extend(
            PiiMatch(token.start, token.start + token.len, "NOUN")
            for token in _tokenize_korean(text)
            if token.tag in _NOUN_TAGS and token.len > 0
        )
    return _merge_matches(candidates)


def _untokenized_ranges(text: str) -> Iterator[tuple[int, int]]:
    start = 0
    for token in _TOKEN.finditer(text):
        if start < token.start():
            yield start, token.start()
        start = token.end()
    if start < len(text):
        yield start, len(text)


def _detect_with_policy(
    text: str,
    dictionary: DictionaryMatcher | None,
    nouns: bool,
    numbers: bool,
    policy: DetectionPolicy,
) -> list[PiiMatch]:
    # Keep field context on both sides of existing tokens without analyzing them.
    source = _TOKEN.sub(lambda match: " " * len(match[0]), text)
    matches = _detect_unit(source, dictionary, nouns, numbers, policy)
    if source is text or not matches:
        return matches

    clipped = []
    index = 0
    for start, end in _untokenized_ranges(text):
        while index < len(matches) and matches[index].start < end:
            match = matches[index]
            left, right = max(start, match.start), min(end, match.end)
            if left == match.start and right == match.end:
                clipped.append(match)
            else:
                value = text[left:right]
                stripped = value.strip()
                if stripped:
                    offset = left + len(value) - len(value.lstrip())
                    clipped.append(PiiMatch(offset, offset + len(stripped), match.kind))
            if match.end > end:
                break
            index += 1
    return clipped


def _detect_custom(
    text: str, detector: Detector, kinds: frozenset[str] | None
) -> list[PiiMatch]:
    candidates = []
    for match in detector(text):
        if (
            not isinstance(match, PiiMatch)
            or type(match.start) is not int or type(match.end) is not int
            or not 0 <= match.start < match.end <= len(text)
            or not isinstance(match.kind, str) or not match.kind.strip()
        ):
            raise ValueError("Detector must return PiiMatch spans in the input text")
        if kinds is None or match.kind in kinds:
            candidates.append(match)

    candidates.sort(key=lambda match: match.start)
    tokens = iter(_TOKEN.finditer(text))
    token = next(tokens, None)
    found = []
    for match in candidates:
        while token is not None and token.end() <= match.start:
            token = next(tokens, None)
        if token is None or match.end <= token.start():
            found.append(match)
        elif match.start < token.start() or match.end > token.end():
            raise ValueError("Detector span crosses an existing Veilkit token")
    return found


def _add_korean_prose(
    text: str, matches: list[PiiMatch], kinds: frozenset[str] | None
) -> list[PiiMatch]:
    from ._ko_prose import prose_matches

    proposals = sorted(
        (
            PiiMatch(offset + start, offset + end, kind)
            for offset, stop in _untokenized_ranges(text)
            for start, end, kind in prose_matches(text[offset:stop], kinds)
        ),
        key=lambda match: (match.start, -match.end),
    )
    if not proposals:
        return matches

    # Keep established detector results exact when a proposal overlaps them.
    result = []
    index = 0
    for proposal in proposals:
        while index < len(matches) and matches[index].end <= proposal.start:
            result.append(matches[index])
            index += 1
        if (
            (index == len(matches) or proposal.end <= matches[index].start)
            and (not result or result[-1].end <= proposal.start)
        ):
            result.append(proposal)
    result.extend(matches[index:])
    return result


def detect(
    text: str,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
    mode: MaskMode = "pii",
    detector: Detector | None = None,
) -> list[PiiMatch]:
    """Return ordered spans for the selected policy or the entire input."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    _validate_options(nouns, numbers)
    _check_policy(policy)
    if _whole_mode(mode):
        return [PiiMatch(0, len(text), "ALL")] if text else []
    if policy is not None:
        if policy.kinds is not None and not policy.kinds:
            return []
        matches = _detect_with_policy(
            text, dictionary, nouns, _uses_numbers(numbers, policy), policy
        )
    elif not (nouns or numbers):
        matches = _detect_unit(text, dictionary, nouns, numbers)
    else:
        matches = [
            PiiMatch(start + match.start, start + match.end, match.kind)
            for start, end in _untokenized_ranges(text)
            for match in _detect_unit(text[start:end], dictionary, nouns, numbers)
        ]
    if (
        policy is not None
        and policy.korean_prose
        and "ko" in policy.languages
        and "KR" in policy.regions
        and (policy.kinds is None or not _KOREAN_PROSE_KINDS.isdisjoint(policy.kinds))
        and not text.isascii()
        and _HANGUL.search(text)
    ):
        matches = _add_korean_prose(text, matches, policy.kinds)
    if detector is not None:
        matches.extend(_detect_custom(text, detector, None if policy is None else policy.kinds))
        return _merge_matches(matches)
    return matches


detect_pii = detect
