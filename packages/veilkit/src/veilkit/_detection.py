"""Detect structured PII using rules adapted from POOKA's privacy pipeline."""

import calendar
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from itertools import chain

from ._fields import FIELD_KINDS, field_matches
from ._internet import ipv6_addresses, mailboxes
from ._korean import tokenize as _tokenize_korean
from ._lexicons import (
    Cue,
    context_haystack,
    legacy_context_patterns,
    may_contain,
    may_contain_kr_cue_near,
    near,
)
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
# Start with an ASCII digit so the regex engine can skip other characters.
# The lookbehind still rejects a preceding Unicode decimal digit.
_ASCII_NUMBER_START = r"[0-9](?<!\d[0-9])"
_COMPACT_CARD = re.compile(_ASCII_NUMBER_START + r"[0-9]{12,18}(?!\d)")
_GROUPED_CARD = re.compile(
    _ASCII_NUMBER_START
    + r"[0-9]{3}([ -])(?:[0-9]{4}\1[0-9]{4}\1[0-9]{4}|[0-9]{6}\1[0-9]{4,5})(?!\d)"
)
_GROUPED_19_DIGIT_CARD = re.compile(
    _ASCII_NUMBER_START + r"[0-9]{3}([ -])[0-9]{4}\1[0-9]{4}\1[0-9]{4}\1[0-9]{3}(?!\d)"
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
_PHONE_SUBSCRIBER = r"(?:[-. \t]?[0-9]{4}){2}"
# Expose the literal starts so the regex engine can skip other characters.
_NON_GEOGRAPHIC_PHONE = re.compile(
    rf"070{_PHONE_SUBSCRIBER}|\(070\){_PHONE_SUBSCRIBER}"
    rf"|\+82[-. \t]?(?:0?70|\(0?70\)){_PHONE_SUBSCRIBER}"
    r"|1(?P<representative>[568][0-9]{2}-[0-9]{4})"
)
_PHONE_IDENTIFIER = re.compile(
    r"(?:계좌(?:[ \t]*번호)?|카드[ \t]*번호|"
    r"(?:주문|예약|승인|배송|송장|운송장|상품|고객|접수|시리얼)[ \t]*(?:번호|코드)|"
    r"\b(?:account|order|tracking|serial|invoice|sku|id)(?:[ \t]+(?:number|no\.?|id|code))?)"
    r"[ \t]*[:：=]?[ \t]*$",
    re.IGNORECASE,
)
_PHONE_LEFT_EDGE = re.compile(r"[\dA-Za-z_+./]")
_PHONE_RIGHT_EDGE = re.compile(r"[\dA-Za-z_/]")
_PHONE_LINKED_LEFT = re.compile(
    r"(?:\d[ \t]*[-/‐‑–—−][ \t]*|\d[.:]|[A-Za-z_][-./][ \t]*)$"
)
_PHONE_LINKED_RIGHT = re.compile(r"(?:[ \t]*[-/‐‑–—−][ \t]*|[.:])\d")
_REPRESENTATIVE_RANGE = re.compile(
    r"[ \t]*(?:(?:만|천|억)[ \t]*원|원|년(?:도|대)?|월)"
    r"(?:짜리|까지|부터|에서|으로|입니다|이에요|의|이|에|을|을까)?(?![가-힣A-Za-z])"
)
_ACCOUNT = re.compile(
    _ASCII_NUMBER_START
    + r"(?:[0-9]{9,13}|[0-9]{1,5}(?:-[0-9]{2,6}-[0-9]{2,8}(?:-[0-9]{1,6})?"
    r"|(?P<spaced>(?:[ \t]+[0-9]{2,8}){2,4})(?!-[0-9])))(?!\d)"
)
_DATE_ACCOUNT = re.compile(r"(?:19|20)[0-9]{2}-[01]?[0-9]-[0-3]?[0-9]")
_ACCOUNT_LABEL = re.compile(
    r"(?<!\w)(?:(?:입금|송금)?계좌(?:[ \t]*번호)?|account(?:[ \t]+(?:number|no\.?))?|acct)"
    r"[ \t]*[:：]?[ \t]*$",
    re.IGNORECASE,
)
_NON_ACCOUNT_SUFFIX = re.compile(
    r"[ \t]*(?:(?:만|천|억)[ \t]*원|원|개|명|년|월|일)(?![가-힣])"
)
_ORDER_CONTEXT = re.compile(r"주문|예약|운송장|송장")
_EXTRA_CARD_GROUP = re.compile(r"[- ][0-9]")
_ENGLISH_FINANCIAL_REGIONS = frozenset({"AU", "CA", "EU", "UK", "US"})
_ENGLISH_ACCOUNT = re.compile(
    r"(?<![\w.])(?<![0-9]-)(?:[0-9]{10,14}|[0-9]{2,8}(?:-[0-9]{2,8}){1,4}"
    r"|[0-9]{2,8}(?:[ \t]+[0-9]{2,8}){1,4})(?!\w|[.:-][0-9])"
)
_ENGLISH_ORDER = re.compile(r"\b(?:order|invoice|tracking|quantity)\b", re.IGNORECASE)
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


def _near_keyword(text: str, start: int, keywords: re.Pattern[str]) -> bool:
    return keywords.search(text, max(0, start - _KEYWORD_WINDOW), start) is not None


def _valid_account(text: str, match: re.Match[str]) -> bool:
    return _near_keyword(text, match.start(), _ACCOUNT_KEYWORDS)


def _valid_passport(text: str, match: re.Match[str]) -> bool:
    return _near_keyword(text, match.start(), _PASSPORT_KEYWORDS)


def _attached(
    text: str, cue: Cue, start: int, end: int, separators: str = " \t-"
) -> bool:
    gap = text[cue.end : start] if cue.end <= start else text[end : cue.start]
    return len(gap) <= 2 and not gap.strip(separators)


def _extend(text: str, start: int, end: int, cues: list[Cue]) -> tuple[int, int]:
    attached = [cue for cue in cues if _attached(text, cue, start, end)]
    return min([start, *(cue.start for cue in attached)]), max(
        [end, *(cue.end for cue in attached)]
    )


def _account_candidate(
    text: str, match: re.Match[str], *, has_bank: bool
) -> PiiMatch | None:
    start, end = match.span()
    spaced = match.lastgroup == "spaced"
    value = match[0]
    previous = not spaced and _valid_account(text, match)
    if not has_bank and not spaced:
        return PiiMatch(start, end, "ACCOUNT") if previous else None
    if not previous and (
        not 10 <= sum(char.isdigit() for char in value) <= 14
        or _DATE_ACCOUNT.fullmatch(value)
        or _MOBILE.fullmatch(value)
        or _LANDLINE.fullmatch(value)
        or _RRN.fullmatch(value)
        or _NON_ACCOUNT_SUFFIX.match(text, end)
        or _ORDER_CONTEXT.search(text, max(0, start - _KEYWORD_WINDOW), end + 8)
    ):
        return None
    cues = (
        [cue for _, cue in near(text, start, end, ("bank",), region="KR")]
        if has_bank
        else []
    )
    strong = any(cue.strong for cue in cues)
    if spaced:
        if not strong and not _ACCOUNT_LABEL.search(
            text,
            max(0, start - _KEYWORD_WINDOW),
            start,
        ):
            return None
    elif (
        not previous
        and not strong
        and not any(_attached(text, cue, start, end) for cue in cues)
    ):
        return None
    return PiiMatch(*_extend(text, start, end, cues), "ACCOUNT")


def _english_account(
    text: str,
    match: re.Match[str],
    regions: tuple[str, ...],
) -> PiiMatch | None:
    start, end = match.span()
    if (
        not 10 <= sum(char.isdigit() for char in match[0]) <= 14
        or (text[end : end + 1] == "-" and text[end + 1 : end + 2].isdigit())
        or _ENGLISH_ORDER.search(text, max(0, start - 12), min(len(text), end + 12))
    ):
        return None
    bank_cues = []
    hint = institution_hint = False
    for region in regions:
        for category, cue in near(
            text,
            start,
            end,
            ("bank", "account_hint", "institution_hint"),
            region=region,
        ):
            if category == "bank":
                bank_cues.append(cue)
            elif category == "account_hint":
                hint = hint or _attached(text, cue, start, end, " \t-:.")
            else:
                institution_hint = institution_hint or _attached(
                    text, cue, start, end, " \t-:."
                )
    if not (
        hint or (institution_hint and bank_cues) or any(cue.strong for cue in bank_cues)
    ):
        return None
    return PiiMatch(*_extend(text, start, end, bank_cues), "ACCOUNT")


def _english_accounts(
    text: str,
    regions: tuple[str, ...],
    existing: list[PiiMatch],
) -> Iterator[PiiMatch]:
    occupied = iter(
        sorted(
            (hit for hit in existing if hit.kind != "ACCOUNT"),
            key=lambda hit: hit.start,
        )
    )
    hit = next(occupied, None)
    for match in _ENGLISH_ACCOUNT.finditer(text):
        while hit is not None and hit.end <= match.start():
            hit = next(occupied, None)
        if hit is not None and hit.start < match.end():
            continue
        if (candidate := _english_account(text, match, regions)) is not None:
            yield candidate


_CARD_FIRST_DIGITS = frozenset("234569")


def _card_candidate(
    text: str,
    match: re.Match[str],
    has_issuer: bool,
    korean: bool,
) -> PiiMatch | None:
    start, end = match.span()
    digits = match[0].replace("-", "").replace(" ", "")
    # Issued card numbers start with 2-6 or 9; other Luhn-valid numbers are
    # usually timestamps or counters and need the same cue as a checksum miss.
    checksum = _luhn(digits)
    valid = checksum and digits[0] in _CARD_FIRST_DIGITS
    if valid and (not has_issuer or not korean):
        return PiiMatch(start, end, "CARD")
    if not valid and (
        not korean
        or (len(digits) != 16 and not checksum)
        or _EXTRA_CARD_GROUP.match(text, end)
        or (
            start >= 2
            and _EXTRA_CARD_GROUP.fullmatch(text, start - 1, start + 1)
            and text[start - 2].isdigit()
        )
    ):
        return None
    cues = near(text, start, end, ("card_issuer", "card_hint"), region="KR")
    if not valid and not any(
        cue.strong and _attached(text, cue, start, end, " \t-:：") for _, cue in cues
    ):
        return None
    return PiiMatch(
        *_extend(
            text, start, end, [cue for kind, cue in cues if kind == "card_issuer"]
        ),
        "CARD",
    )


def _plain_ipv4(text: str, match: re.Match[str]) -> bool:
    start = match.start()
    if not start or text[start - 1] != ":":
        return True
    prefix = start - 1
    while prefix and text[prefix - 1] in "0123456789abcdefABCDEF":
        prefix -= 1
    return not prefix or text[prefix - 1] != ":"


def _valid_non_geographic_phone(text: str, match: re.Match[str]) -> bool:
    start, end = match.span()
    left = max(0, start - _KEYWORD_WINDOW)
    return not (
        (start and _PHONE_LEFT_EDGE.fullmatch(text, start - 1, start))
        or _PHONE_RIGHT_EDGE.match(text, end)
        or _PHONE_IDENTIFIER.search(text, left, start)
        or _PHONE_LINKED_LEFT.search(text, left, start)
        or _PHONE_LINKED_RIGHT.match(text, end)
        or (
            match.lastgroup == "representative"
            and _REPRESENTATIVE_RANGE.match(text, end)
        )
    )


def _non_geographic_phones(text: str, existing: list[PiiMatch]) -> Iterator[PiiMatch]:
    matches = [
        match
        for match in _NON_GEOGRAPHIC_PHONE.finditer(text)
        if _valid_non_geographic_phone(text, match)
    ]
    if not matches:
        return
    occupied = (hit for hit in existing if hit.kind != "NUMBER")
    hit = next(occupied, None)
    for match in matches:
        while hit is not None and hit.end <= match.start():
            hit = next(occupied, None)
        if hit is None or match.end() <= hit.start:
            yield PiiMatch(*match.span(), "PHONE")


_RULES = (
    ("RRN", _RRN, _valid_rrn),
    ("BIZNO", _BIZNO, _valid_business_number),
    ("CARD", _COMPACT_CARD, None),
    ("CARD", _GROUPED_CARD, None),
    ("CARD", _GROUPED_19_DIGIT_CARD, None),
    ("PHONE", _MOBILE, None),
    ("PHONE", _LANDLINE, None),
    ("ACCOUNT", _ACCOUNT, None),
    ("PASSPORT", _PASSPORT, _valid_passport),
    ("IP", _IPV4, _plain_ipv4),
)
_PRIORITY = {kind: index for index, (kind, _, _) in enumerate(_RULES, start=1)}
_PRIORITY["EMAIL"] = 0
_PRIORITY.update(
    (kind, -index)
    for index, kind in enumerate(
        (
            "IBAN",
            "US_SSN",
            "UK_NINO",
            "UK_NHS_NUMBER",
            "CA_SIN",
            "AU_TFN",
            "IE_PPSN",
            "ES_DNI",
            "ES_NIE",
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
_LOCAL_CUE_MIN_CHARS = 256
_LOCAL_CUE_LIMIT = 4


def _card_candidates(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    # A preceding numeric field can hide a valid card during checksum verification.
    start = 0
    while (match := pattern.search(text, start)) is not None:
        yield match
        start = match.start() + 1


def _rule_candidates(
    text: str,
    rules: Iterable[_Rule],
    kinds: frozenset[str] | None = None,
    *,
    include_zone: bool = False,
    korean: bool = True,
) -> list[PiiMatch]:
    candidates: list[PiiMatch] = []
    if kinds is None or "EMAIL" in kinds:
        candidates.extend(
            PiiMatch(start, end, "EMAIL") for start, end in mailboxes(text)
        )
    if (kinds is None or "IP" in kinds) and ":" in text:
        candidates.extend(
            PiiMatch(start, end, "IP")
            for start, end in ipv6_addresses(text, include_zone=include_zone)
        )
    has_bank = has_issuer = None
    haystack = None
    # Amortize the document-wide lookup when a text contains many candidates.
    local_checks = _LOCAL_CUE_LIMIT if len(text) >= _LOCAL_CUE_MIN_CHARS else 0
    for kind, pattern, validate in rules:
        if kind == "ACCOUNT":
            for match in pattern.finditer(text):
                candidate_has_bank = has_bank
                if candidate_has_bank is None and local_checks:
                    local_checks -= 1
                    if not may_contain_kr_cue_near(text, *match.span(), "bank"):
                        candidate_has_bank = False
                if candidate_has_bank is None:
                    if haystack is None:
                        haystack = context_haystack(text)
                    has_bank = candidate_has_bank = may_contain(
                        haystack, "bank", region="KR"
                    )
                if candidate_has_bank or match.lastgroup == "spaced":
                    if (
                        candidate := _account_candidate(
                            text, match, has_bank=candidate_has_bank
                        )
                    ) is not None:
                        candidates.append(candidate)
                elif _valid_account(text, match):
                    candidates.append(PiiMatch(*match.span(), kind))
        elif kind == "CARD":
            for match in _card_candidates(pattern, text):
                candidate_has_issuer = has_issuer
                if candidate_has_issuer is None and korean and local_checks:
                    local_checks -= 1
                    if not may_contain_kr_cue_near(text, *match.span(), "card_issuer"):
                        candidate_has_issuer = False
                if candidate_has_issuer is None:
                    if korean and haystack is None:
                        haystack = context_haystack(text)
                    has_issuer = candidate_has_issuer = (
                        haystack is not None
                        and korean
                        and may_contain(haystack, "card_issuer", region="KR")
                    )
                if (
                    candidate := _card_candidate(
                        text, match, candidate_has_issuer, korean
                    )
                ) is not None:
                    candidates.append(candidate)
        else:
            for match in pattern.finditer(text):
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
    *,
    has_ascii_digit: bool | None = None,
) -> list[PiiMatch]:
    if has_ascii_digit is None:
        has_ascii_digit = _ASCII_DIGIT.search(text) is not None
    rules = _RULES if has_ascii_digit else _NONNUMERIC_RULES
    kinds = None if policy is None else policy.kinds
    english_regions = ()
    if policy is not None:
        english_regions = tuple(
            region for region in policy.regions if region in _ENGLISH_FINANCIAL_REGIONS
        )
        rules = tuple(
            rule
            for rule in rules
            if ("KR" in policy.regions or rule[0] in _GLOBAL_RULE_KINDS)
            and (kinds is None or rule[0] in kinds)
        )
    candidates = _rule_candidates(
        text,
        rules,
        kinds,
        include_zone=policy is not None,
        korean=policy is None or "KR" in policy.regions,
    )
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
        if english_regions and (kinds is None or "ACCOUNT" in kinds):
            candidates.extend(_english_accounts(text, english_regions, candidates))
        if policy.word_level != "none":
            candidates.extend(
                PiiMatch(*span)
                for span in word_matches(
                    text, policy.languages, policy.word_level, kinds
                )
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


def _clip_token_matches(text: str, matches: list[PiiMatch]) -> list[PiiMatch]:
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


def _with_financial_recall(
    text: str, matches: list[PiiMatch], kinds: frozenset[str] | None
) -> list[PiiMatch]:
    from ._financial_spans import declared_account, number_body, span_candidates

    proposals = span_candidates(text, kinds)
    first_proposal = next(proposals, None)
    if first_proposal is None:
        return matches
    starts = [hit.start for hit in matches]
    ends = [hit.end for hit in matches]
    extra = []
    replaced = set()
    bodies: dict[int, tuple[int, int]] = {}
    explicit_accounts = set()
    for proposal in chain((first_proposal,), proposals):
        start, end, kind = proposal.start, proposal.end, proposal.kind
        body_start, body_end = proposal.body
        first, last = bisect_right(ends, start), bisect_left(starts, end)
        established = [
            index for index in range(first, last) if matches[index].kind != "NUMBER"
        ]
        if len(established) > 1 or (extra and extra[-1].end > start):
            continue
        if established:
            index = established[0]
            current = matches[index]
            if current.kind not in {"ACCOUNT", "CARD"} or index in replaced:
                continue
            if (
                current.kind == "ACCOUNT"
                and kind != "ACCOUNT"
                and (
                    index in explicit_accounts or declared_account(text, current.start)
                )
            ):
                explicit_accounts.add(index)
                continue
            if (
                not proposal.trims_suffix
                and kind == current.kind
                and current.start <= start
                and end <= current.end
            ):
                continue
            if index not in bodies:
                bodies[index] = number_body(text, current.start, current.end)
            old_start, old_end = bodies[index]
            trims_card_suffix = (
                proposal.trims_suffix
                and kind == current.kind == "CARD"
                and current.end == old_end
            )
            if old_start != body_start or (
                old_end > body_end and not trims_card_suffix
            ):
                continue
            if old_end < body_end and not (
                (kind == current.kind == "CARD" and proposal.extends_card)
                or kind == current.kind == "ACCOUNT"
                and (start < body_start or body_end < end)
            ):
                continue
            # Structured fields may already cover more than the numeric value.
            start = min(start, current.start)
            if not trims_card_suffix:
                end = max(end, current.end)
            if extra and extra[-1].end > start:
                continue
            replaced.add(index)
        extra.append(PiiMatch(start, end, kind))
    if not extra:
        return matches
    return _merge_matches(
        [match for index, match in enumerate(matches) if index not in replaced] + extra
    )


def _detect_with_policy(
    text: str,
    dictionary: DictionaryMatcher | None,
    nouns: bool,
    numbers: bool,
    policy: DetectionPolicy,
) -> tuple[list[PiiMatch], bool]:
    # Keep field context on both sides of existing tokens without analyzing them.
    source = _TOKEN.sub(lambda match: " " * len(match[0]), text)
    has_ascii_digit = _ASCII_DIGIT.search(source) is not None
    matches = _detect_unit(
        source, dictionary, nouns, numbers, policy, has_ascii_digit=has_ascii_digit
    )
    if source is not text and matches:
        matches = _clip_token_matches(text, matches)
    kinds = policy.kinds
    if (
        policy.korean_finance
        and "KR" in policy.regions
        and (kinds is None or not kinds.isdisjoint({"ACCOUNT", "CARD"}))
        and has_ascii_digit
    ):
        # Financial number runs must never join across already masked fields.
        separated = (
            _TOKEN.sub(lambda match: "|" * len(match[0]), text)
            if source is not text
            else text
        )
        matches = _with_financial_recall(separated, matches, kinds)
    # Phone candidates use the original text, which can still contain token digits.
    return matches, has_ascii_digit or source is not text


def _detect_custom(
    text: str, detector: Detector, kinds: frozenset[str] | None
) -> list[PiiMatch]:
    candidates = []
    for match in detector(text):
        if (
            not isinstance(match, PiiMatch)
            or type(match.start) is not int
            or type(match.end) is not int
            or not 0 <= match.start < match.end <= len(text)
            or not isinstance(match.kind, str)
            or not match.kind.strip()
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
        if (index == len(matches) or proposal.end <= matches[index].start) and (
            not result or result[-1].end <= proposal.start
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
    may_have_ascii_digit = True
    if policy is not None:
        if policy.kinds is not None and not policy.kinds:
            return []
        matches, may_have_ascii_digit = _detect_with_policy(
            text, dictionary, nouns, _uses_numbers(numbers, policy), policy
        )
    elif not (nouns or numbers):
        may_have_ascii_digit = _ASCII_DIGIT.search(text) is not None
        matches = _detect_unit(
            text, dictionary, nouns, numbers, has_ascii_digit=may_have_ascii_digit
        )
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
        matches.extend(
            _detect_custom(text, detector, None if policy is None else policy.kinds)
        )
        matches = _merge_matches(matches)
    if may_have_ascii_digit and (
        policy is None
        or (
            "KR" in policy.regions and (policy.kinds is None or "PHONE" in policy.kinds)
        )
    ) and (
        "070" in text or "+82" in text or "15" in text or "16" in text or "18" in text
    ):
        extra_phones = list(_non_geographic_phones(text, matches))
        if extra_phones:
            return _merge_matches(matches + extra_phones)
    return matches


detect_pii = detect
