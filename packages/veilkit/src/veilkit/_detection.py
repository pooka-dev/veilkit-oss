"""Detect structured PII using rules adapted from POOKA's privacy pipeline."""

import calendar
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from ._korean import tokenize as _tokenize_korean


@dataclass(frozen=True, slots=True)
class PiiMatch:
    """Offsets into the input string and the detection category."""

    start: int
    end: int
    kind: str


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


_EMAIL_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]"
_EMAIL = re.compile(
    rf"(?<!{_EMAIL_ATOM})(?:(?<!\.)|(?<=\.\.)){_EMAIL_ATOM}+(?:\.{_EMAIL_ATOM}+)*@"
    r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![A-Za-z0-9-])"
)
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
    r"(?<![\d.])(?:(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\.){3}"
    r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])(?!\d|\.[0-9])"
)
_ACCOUNT_KEYWORDS = re.compile(
    r"계좌|입금|송금|이체|은행|뱅크|account|acct|iban", re.IGNORECASE
)
_PASSPORT_KEYWORDS = re.compile(r"여권|passport", re.IGNORECASE)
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
    digits = re.sub(r"\D", "", match[0])
    total = 0
    for index, character in enumerate(reversed(digits)):
        digit = int(character)
        if index % 2:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _near_keyword(text: str, start: int, keywords: re.Pattern[str]) -> bool:
    return keywords.search(text[max(0, start - _KEYWORD_WINDOW) : start]) is not None


def _valid_account(text: str, match: re.Match[str]) -> bool:
    return _near_keyword(text, match.start(), _ACCOUNT_KEYWORDS)


def _valid_passport(text: str, match: re.Match[str]) -> bool:
    return _near_keyword(text, match.start(), _PASSPORT_KEYWORDS)


_RULES = (
    ("EMAIL", _EMAIL, None),
    ("RRN", _RRN, _valid_rrn),
    ("BIZNO", _BIZNO, _valid_business_number),
    ("CARD", _COMPACT_CARD, _valid_card),
    ("CARD", _GROUPED_CARD, _valid_card),
    ("CARD", _GROUPED_19_DIGIT_CARD, _valid_card),
    ("PHONE", _MOBILE, None),
    ("PHONE", _LANDLINE, None),
    ("ACCOUNT", _ACCOUNT, _valid_account),
    ("PASSPORT", _PASSPORT, _valid_passport),
    ("IP", _IPV4, None),
)
_PRIORITY = {kind: index for index, (kind, _, _) in enumerate(_RULES)}
_PRIORITY.update(
    (kind, len(_RULES) + offset)
    for offset, kind in enumerate(("DICTIONARY", "NUMBER", "NOUN"))
)
_Rule = tuple[str, re.Pattern[str], Callable[[str, re.Match[str]], bool] | None]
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
# Keep new rule kinds eligible until their required characters are known.
_RULES_BY_LANDMARK = {
    (at, digit): tuple(
        rule
        for rule in _RULES
        if (at or rule[0] != "EMAIL") and (digit or rule[0] not in _NUMERIC_KINDS)
    )
    for at in (False, True)
    for digit in (False, True)
}


def _card_candidates(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    # A preceding numeric field can hide a valid card during checksum verification.
    start = 0
    while (match := pattern.search(text, start)) is not None:
        yield match
        start = match.start() + 1


def _rule_candidates(text: str, rules: Iterable[_Rule]) -> list[PiiMatch]:
    candidates: list[PiiMatch] = []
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
            if _PRIORITY[previous.kind] <= _PRIORITY[candidate.kind]
            else candidate.kind
        )
        # Mask the union to avoid leaking an overlapping suffix.
        found[-1] = PiiMatch(previous.start, max(previous.end, candidate.end), kind)
    return found


def _validate_options(nouns: bool, numbers: bool) -> None:
    if type(nouns) is not bool or type(numbers) is not bool:
        raise TypeError("nouns and numbers must be booleans")


def _detect_unit(
    text: str, dictionary: DictionaryMatcher | None, nouns: bool, numbers: bool
) -> list[PiiMatch]:
    at = str.__contains__(text, "@")
    digit = _ASCII_DIGIT.search(text) is not None
    candidates = _rule_candidates(text, _RULES_BY_LANDMARK[at, digit])
    if dictionary is not None:
        candidates.extend(dictionary._matches(text))
    if numbers:
        candidates.extend(
            PiiMatch(*match.span(), "NUMBER") for match in _NUMBER.finditer(text)
        )
    if nouns and _HANGUL.search(text):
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


def detect(
    text: str,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
) -> list[PiiMatch]:
    """Return ordered spans using PII rules and optional Korean nouns and numbers."""
    _validate_options(nouns, numbers)
    if not (nouns or numbers):
        return _detect_unit(text, dictionary, nouns, numbers)

    return [
        PiiMatch(start + match.start, start + match.end, match.kind)
        for start, end in _untokenized_ranges(text)
        for match in _detect_unit(text[start:end], dictionary, nouns, numbers)
    ]


detect_pii = detect
