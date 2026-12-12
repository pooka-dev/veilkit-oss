"""Detect structured PII using rules adapted from POOKA's privacy pipeline."""

import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass
from itertools import accumulate, chain
from operator import attrgetter

from ._custom_rules import Allowlist
from ._fields import FIELD_KINDS, field_matches
from ._internet import ipv6_addresses, mailboxes
from ._packs import detect_packs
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
    Policy,
    MaskMode,
    _resolve_policy,
    _whole_mode,
)
from ._regions import (
    _DROP_DIGITS,
    _luhn,
    international_phones,
    regional_matches,
    valid_business_number,
    valid_rrn_date,
)
from ._words import word_matches


@dataclass(frozen=True, slots=True)
class Match:
    """Offsets into the input string and the detection category."""

    start: int
    end: int
    kind: str


Detector = Callable[[str], Iterable[Match]]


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

    def _matches(self, text: str) -> Iterator[Match]:
        if self._automaton:
            for end, length in self._automaton.iter(text):
                yield Match(end + 1 - length, end + 1, "DICTIONARY")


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
    return valid_rrn_date(*map(int, match.groups()))


def _valid_business_number(_text: str, match: re.Match[str]) -> bool:
    return valid_business_number("".join(match.groups()))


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


def _labeled_account(text: str, start: int) -> bool:
    return (
        _ACCOUNT_LABEL.search(text, max(0, start - _KEYWORD_WINDOW), start)
        is not None
    )


def _account_candidate(
    text: str, match: re.Match[str], *, has_bank: bool
) -> Match | None:
    start, end = match.span()
    spaced = match.lastgroup == "spaced"
    value = match[0]
    previous = not spaced and _valid_account(text, match)
    if not has_bank and not spaced:
        return Match(start, end, "ACCOUNT") if previous else None
    if not previous and (
        # The pattern matches ASCII digits only, so this counts every digit.
        not 10 <= len(value) - len(value.translate(_DROP_DIGITS)) <= 14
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
    return Match(*_extend(text, start, end, cues), "ACCOUNT")


def _english_account(
    text: str,
    match: re.Match[str],
    regions: tuple[str, ...],
) -> tuple[Match, bool] | None:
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
    span = _extend(text, start, end, bank_cues)
    return Match(*span, "ACCOUNT"), hint or institution_hint or span != (start, end)


def _english_accounts(
    text: str,
    regions: tuple[str, ...],
    existing: list[Match],
    explicit: set[Match],
) -> Iterator[Match]:
    # A bank name can stand next to a number that a context-free ID rule also matches.
    occupied = iter(
        sorted(
            (
                hit
                for hit in existing
                if hit.kind != "ACCOUNT"
                # A card leaves the explicit tier when it is grouped with a stronger kind.
                and (
                    (hit.kind not in _CONTEXT_FREE_IDS and hit.kind != "CARD")
                    or hit in explicit
                )
            ),
            key=lambda hit: hit.start,
        )
    )
    hit = next(occupied, None)
    for match in _ENGLISH_ACCOUNT.finditer(text):
        while hit is not None and hit.end <= match.start():
            hit = next(occupied, None)
        if hit is not None and hit.start < match.end():
            continue
        if (result := _english_account(text, match, regions)) is not None:
            candidate, attached = result
            if attached:
                explicit.add(candidate)
            yield candidate


_CARD_FIRST_DIGITS = frozenset("234569")


def _card_candidate(
    text: str,
    match: re.Match[str],
    has_issuer: bool,
    korean: bool,
) -> Match | None:
    start, end = match.span()
    digits = match[0].replace("-", "").replace(" ", "")
    # Issued card numbers start with 2-6 or 9; other Luhn-valid numbers are
    # usually timestamps or counters and need the same cue as a checksum miss.
    checksum = _luhn(digits)
    valid = checksum and digits[0] in _CARD_FIRST_DIGITS
    if valid and (not has_issuer or not korean):
        return Match(start, end, "CARD")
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
    return Match(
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


def _non_geographic_phones(text: str, existing: list[Match]) -> Iterator[Match]:
    # Skip a number that an existing match already covers. A partial overlap,
    # such as a custom match inside the number, merges with the whole number.
    occupied = [hit for hit in existing if hit.kind != "NUMBER"]
    index, reach = 0, -1
    for match in _NON_GEOGRAPHIC_PHONE.finditer(text):
        start, end = match.span()
        while index < len(occupied) and occupied[index].start <= start:
            reach = max(reach, occupied[index].end)
            index += 1
        if reach < end and _valid_non_geographic_phone(text, match):
            yield Match(start, end, "PHONE")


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
_PRIORITY.update(
    {
        "PRIVATE_KEY": -15,
        "CREDENTIAL_URL": -14,
        "API_KEY": -13,
        "JWT": -12,
        "SECRET": -11,
    }
)
_FIELD_PRIORITY = len(_RULES)
_PRIORITY.update(
    (kind, _FIELD_PRIORITY + offset)
    for offset, kind in enumerate(
        (
            "CONTRACT_ID",
            "BUSINESS_METRIC",
            "CURRENCY",
            "PERCENTAGE",
            "FISCAL_PERIOD",
            "URL",
            "DATE",
            "CODE",
            "DICTIONARY",
            "NUMBER",
            "PROPER_NOUN",
            "NOUN",
            "WORD",
        ),
        start=1,
    )
)
_Rule = tuple[str, re.Pattern[str], Callable[[str, re.Match[str]], bool] | None]
# These rules use South Korean formats. The others run in every policy.
_KR_RULE_KINDS = frozenset({"RRN", "BIZNO", "PHONE"})
_CONTEXT_FREE_IDS = frozenset(
    {"RRN", "BIZNO", "US_SSN", "UK_NINO", "ES_DNI", "ES_NIE"}
)
_ASCII_DIGITS = "0123456789"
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
    r"|(?<![A-Za-z0-9_])VK_[0-9a-f]{8}_[A-Z][A-Z0-9_]{0,63}_[1-9][0-9]*(?![A-Za-z0-9_])"
)
# Every _TOKEN form contains one of these marks. Substring tests skip the regex scan.
_TOKEN_MARK = "veilkit"
_SEMANTIC_MARK = "VK_"
_NUMERIC_KINDS = frozenset(
    {"RRN", "BIZNO", "CARD", "PHONE", "ACCOUNT", "PASSPORT", "IP"}
)
_NONNUMERIC_RULES = tuple(rule for rule in _RULES if rule[0] not in _NUMERIC_KINDS)
_START = attrgetter("start")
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
    kinds: frozenset[str] | None,
    explicit: set[Match],
    *,
    korean: bool,
    korean_language: bool,
) -> list[Match]:
    candidates: list[Match] = []
    if kinds is None or "EMAIL" in kinds:
        candidates.extend(
            Match(start, end, "EMAIL")
            for start, end in mailboxes(text, korean=korean_language)
        )
    if (kinds is None or "IP" in kinds) and ":" in text:
        candidates.extend(
            Match(start, end, "IP")
            for start, end in ipv6_addresses(text, include_zone=True)
        )
    has_bank = has_issuer = None
    haystack = None
    # Amortize the document-wide lookup when a text contains many candidates.
    local_checks = _LOCAL_CUE_LIMIT if len(text) >= _LOCAL_CUE_MIN_CHARS else 0
    for kind, pattern, validate in rules:
        if kind == "ACCOUNT":
            if not korean:
                has_bank = False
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
                    candidate = _account_candidate(
                        text, match, has_bank=candidate_has_bank
                    )
                elif _valid_account(text, match):
                    candidate = Match(*match.span(), kind)
                else:
                    continue
                if candidate is None:
                    continue
                candidates.append(candidate)
                # A label or an attached institution states what the number is.
                if (
                    candidate.start,
                    candidate.end,
                ) != match.span() or _labeled_account(text, match.start()):
                    explicit.add(candidate)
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
                    # A card needs its checksum or an attached cue, as explicit as a label.
                    explicit.add(candidate)
        else:
            for match in pattern.finditer(text):
                if validate is None or validate(text, match):
                    candidates.append(Match(*match.span(), kind))

    return candidates


def _priority(kind: str) -> tuple[int, str]:
    if kind in _PRIORITY or kind in FIELD_KINDS:
        return _PRIORITY.get(kind, _FIELD_PRIORITY), ""
    return _FIELD_PRIORITY + 15, kind


def _rank(
    kind: str, tier: bool, order: dict[str, int] | None
) -> tuple[int, int, int, str]:
    if order is not None and kind in order:
        return -1, order[kind], 0, ""
    level, name = _priority(kind)
    # Labeled values and attached institutions (tier 0) outrank context-free formats.
    return 0, tier, level, name


def _merge_matches(
    candidates: list[Match],
    priority: tuple[str, ...] | None = None,
    explicit: Collection[Match] = (),
) -> list[Match]:
    order = {kind: index for index, kind in enumerate(priority)} if priority else None
    # The merge only compares candidates from this list, so identity is enough.
    explicit_ids = {id(match) for match in explicit}
    candidates.sort(key=_START)
    found: list[Match] = []
    tiers: list[bool] = []
    for candidate in candidates:
        tier = not explicit_ids or id(candidate) not in explicit_ids
        if not found or candidate.start >= found[-1].end:
            found.append(candidate)
            tiers.append(tier)
            continue
        previous = found[-1]
        kind = previous.kind
        if candidate.kind == kind:
            tiers[-1] = tiers[-1] and tier
        elif _rank(candidate.kind, tier, order) < _rank(kind, tiers[-1], order):
            kind = candidate.kind
            tiers[-1] = tier
        # Mask the union to avoid leaking an overlapping suffix.
        found[-1] = Match(previous.start, max(previous.end, candidate.end), kind)
    return found


def _has_ascii_digit(text: str) -> bool:
    # Substring tests use a fast search. A regex scan is about 20x slower.
    return any(digit in text for digit in _ASCII_DIGITS)


def _validate_options(nouns: bool, numbers: bool) -> None:
    if type(nouns) is not bool or type(numbers) is not bool:
        raise TypeError("nouns and numbers must be booleans")


def _check_builtins(nouns: bool, numbers: bool, policy: Policy | None) -> None:
    if policy is not None and not policy.builtins and (nouns or numbers):
        raise ValueError("nouns and numbers need a policy with builtins enabled")


def _uses_numbers(numbers: bool, policy: Policy | None) -> bool:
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
    policy: Policy,
    *,
    has_ascii_digit: bool,
) -> list[Match]:
    kinds = policy.kinds
    if not policy.builtins:
        if dictionary is None or (kinds is not None and "DICTIONARY" not in kinds):
            return []
        return _merge_matches(list(dictionary._matches(text)), policy.priority)
    korean = "KR" in policy.regions
    rules = tuple(
        rule
        for rule in (_RULES if has_ascii_digit else _NONNUMERIC_RULES)
        if (korean or rule[0] not in _KR_RULE_KINDS)
        and (kinds is None or rule[0] in kinds)
    )
    explicit: set[Match] = set()
    candidates = _rule_candidates(
        text,
        rules,
        kinds,
        explicit,
        korean=korean,
        korean_language="ko" in policy.languages,
    )
    sensitive_fields = policy.sensitive_fields
    if sensitive_fields is None:
        sensitive_fields = "EU" in policy.regions
    candidates.extend(
        Match(*span)
        for span in regional_matches(
            text, policy.regions, kinds, has_ascii_digit=has_ascii_digit
        )
    )
    fields = [
        Match(*span)
        for span in field_matches(text, policy.languages, sensitive_fields, kinds)
    ]
    explicit.update(fields)
    candidates.extend(fields)
    if has_ascii_digit and (kinds is None or "PHONE" in kinds):
        if korean and "+82" in text:
            # The KR rule delimits the +82 70 numbers it accepts. The fallback
            # still covers the ones it rejects.
            candidates.extend(
                Match(*match.span(), "PHONE")
                for match in _NON_GEOGRAPHIC_PHONE.finditer(text)
                if match[0].startswith("+82")
                and _valid_non_geographic_phone(text, match)
            )
        # A regional number that starts with the same "+" knows where it ends.
        # One that starts later covers only part of the number, so the fallback
        # stays and the merge keeps the whole span.
        phones = sorted(
            (hit.start, hit.end) for hit in candidates if hit.kind == "PHONE"
        )
        starts = [start for start, _ in phones]
        reach = list(accumulate((end for _, end in phones), max))
        for start, end in international_phones(text):
            index = bisect_right(starts, start)
            if not index or reach[index - 1] <= start:
                candidates.append(Match(start, end, "PHONE"))
    english_regions = tuple(
        region for region in policy.regions if region in _ENGLISH_FINANCIAL_REGIONS
    )
    checked = -1
    if has_ascii_digit and english_regions and (kinds is None or "ACCOUNT" in kinds):
        # A card that gives way does not block an English account.
        _demote_shadowed_cards(candidates, explicit)
        checked = len(candidates)
        candidates.extend(
            _english_accounts(text, english_regions, candidates, explicit)
        )
    if policy.word_level != "none":
        candidates.extend(
            Match(*span)
            for span in word_matches(text, policy.languages, policy.word_level, kinds)
        )
    if dictionary is not None and (kinds is None or "DICTIONARY" in kinds):
        candidates.extend(dictionary._matches(text))
    if numbers:
        candidates.extend(
            Match(*match.span(), "NUMBER") for match in _NUMBER.finditer(text)
        )
    if nouns and (kinds is None or "NOUN" in kinds) and _HANGUL.search(text):
        candidates.extend(
            Match(token.start, token.start + token.len, "NOUN")
            for token in _tokenize_korean(text)
            if token.tag in _NOUN_TAGS and token.len > 0
        )
    # Check with every candidate in place: later candidates such as NUMBER can
    # join a card to a stronger kind.
    if len(candidates) != checked:
        _demote_shadowed_cards(candidates, explicit)
    return _merge_matches(candidates, policy.priority, explicit)


def _demote_shadowed_cards(candidates: list[Match], explicit: set[Match]) -> None:
    # A card outranks context-free matches, but in a group of overlapping
    # matches with a kind ranked above CARD, such as a compact RRN, an IBAN or
    # an email address, the cards leave the explicit tier. An explicit field or
    # account in the group still decides, otherwise kind order does as in 0.3.
    # Candidates stay, so no masked range shrinks.
    if not any(hit.kind == "CARD" for hit in explicit):
        return
    card = _priority("CARD")
    cards: list[Match] = []
    end = -1
    stronger = False
    # The merge sorts the same list by start, so sorting it here costs nothing extra.
    candidates.sort(key=_START)
    for hit in candidates:
        if hit.start >= end:
            if stronger:
                explicit.difference_update(cards)
            cards, end, stronger = [], hit.end, False
        end = max(end, hit.end)
        if hit.kind == "CARD":
            cards.append(hit)
        elif _priority(hit.kind) < card:
            stronger = True
    if stronger:
        explicit.difference_update(cards)


def _untokenized_ranges(
    text: str, *, extra_token: re.Pattern[str] | None = None
) -> Iterator[tuple[int, int]]:
    if extra_token is None:
        start = 0
        for token in _TOKEN.finditer(text):
            if start < token.start():
                yield start, token.start()
            start = token.end()
        if start < len(text):
            yield start, len(text)
        return
    spans = sorted(
        [(m.start(), m.end()) for m in _TOKEN.finditer(text)]
        + [(m.start(), m.end()) for m in extra_token.finditer(text)]
    )
    start = 0
    for left, right in spans:
        if start < left:
            yield start, left
        start = max(start, right)
    if start < len(text):
        yield start, len(text)


def _clip_token_matches(
    text: str,
    matches: list[Match],
    *,
    extra_token: re.Pattern[str] | None = None,
) -> list[Match]:
    clipped = []
    index = 0
    for start, end in _untokenized_ranges(text, extra_token=extra_token):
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
                    clipped.append(Match(offset, offset + len(stripped), match.kind))
            if match.end > end:
                break
            index += 1
    return clipped


def _with_financial_recall(
    text: str,
    matches: list[Match],
    kinds: frozenset[str] | None,
    priority: tuple[str, ...] | None = None,
) -> list[Match]:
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
        extra.append(Match(start, end, kind))
    if not extra:
        return matches
    return _merge_matches(
        [match for index, match in enumerate(matches) if index not in replaced] + extra,
        priority,
    )


def _detect_with_policy(
    text: str,
    dictionary: DictionaryMatcher | None,
    nouns: bool,
    numbers: bool,
    policy: Policy,
) -> tuple[list[Match], bool]:
    has_ascii_digit = _has_ascii_digit(text)
    source = text
    # Every token ends in an ASCII ordinal, so text without digits has none.
    if has_ascii_digit and (_TOKEN_MARK in text or _SEMANTIC_MARK in text):
        # Keep field context on both sides of existing tokens without analyzing them.
        source = _TOKEN.sub(lambda match: " " * len(match[0]), text)
        has_ascii_digit = _has_ascii_digit(source)
    matches = _detect_unit(
        source, dictionary, nouns, numbers, policy, has_ascii_digit=has_ascii_digit
    )
    if policy.packs and policy.builtins:
        pack_hits = [
            Match(start, end, kind)
            for start, end, kind in detect_packs(source, policy.packs, policy.kinds)
        ]
        if pack_hits:
            matches = _merge_matches(matches + pack_hits, policy.priority)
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
        matches = _with_financial_recall(separated, matches, kinds, policy.priority)
    # Phone candidates use the original text, which can still contain token digits.
    return matches, has_ascii_digit or source is not text


def _detect_custom(
    text: str, detector: Detector, kinds: frozenset[str] | None
) -> list[Match]:
    candidates = []
    for match in detector(text):
        if (
            not isinstance(match, Match)
            or type(match.start) is not int
            or type(match.end) is not int
            or not 0 <= match.start < match.end <= len(text)
            or not isinstance(match.kind, str)
            or not match.kind.strip()
        ):
            raise ValueError("Detector must return Match spans in the input text")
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
    text: str, matches: list[Match], kinds: frozenset[str] | None
) -> list[Match]:
    from ._ko_prose import prose_matches

    proposals = sorted(
        (
            Match(offset + start, offset + end, kind)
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
    policy: Policy | None = None,
    mode: MaskMode = "detect",
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
) -> list[Match]:
    """Return ordered spans for the selected policy or the entire input."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if allowlist is not None and not isinstance(allowlist, Allowlist):
        raise TypeError("allowlist must be an Allowlist or None")
    _validate_options(nouns, numbers)
    policy = _resolve_policy(policy)
    _check_builtins(nouns, numbers, policy)
    if _whole_mode(mode):
        return [Match(0, len(text), "ALL")] if text else []
    if policy.kinds is not None and not policy.kinds:
        return []
    matches, may_have_ascii_digit = _detect_with_policy(
        text, dictionary, nouns, _uses_numbers(numbers, policy), policy
    )
    if (
        policy.korean_prose
        and "ko" in policy.languages
        and "KR" in policy.regions
        and (policy.kinds is None or not _KOREAN_PROSE_KINDS.isdisjoint(policy.kinds))
        and not text.isascii()
        and _HANGUL.search(text)
    ):
        matches = _add_korean_prose(text, matches, policy.kinds)
    priority = policy.priority
    extra_detectors = policy.detectors
    if extra_detectors or detector is not None:
        custom_hits: list[Match] = []
        for extra in extra_detectors:
            custom_hits.extend(_detect_custom(text, extra, policy.kinds))
        if detector is not None:
            custom_hits.extend(_detect_custom(text, detector, policy.kinds))
        if custom_hits:
            matches = _merge_matches(matches + custom_hits, priority)
    if (
        may_have_ascii_digit
        and policy.builtins
        and "KR" in policy.regions
        and (policy.kinds is None or "PHONE" in policy.kinds)
    ) and (
        "070" in text or "+82" in text or "15" in text or "16" in text or "18" in text
    ):
        extra_phones = list(_non_geographic_phones(text, matches))
        if extra_phones:
            matches = _merge_matches(matches + extra_phones, priority)
    policy_allow = policy.allowlist
    if policy_allow is not None or allowlist is not None:
        matches = [
            hit
            for hit in matches
            if not (
                (policy_allow is not None and policy_allow.allows(text[hit.start : hit.end], hit.kind))
                or (allowlist is not None and allowlist.allows(text[hit.start : hit.end], hit.kind))
            )
        ]
    return matches
