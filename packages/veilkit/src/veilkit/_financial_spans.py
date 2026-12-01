"""Resolve Korean account and card spans using bounded, local format evidence."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from itertools import chain
from unicodedata import decimal

from . import _financial_recall as rules
from ._lexicons import _terms
from ._regions import _luhn

# Known account groupings and common grouped PAN formats. These hold no values.
_ACCOUNT_GROUPS = {
    (2, 2, 6),
    (3, 2, 6),
    (3, 2, 6, 1),
    (3, 3, 6),
    (3, 4, 4, 2),
    (3, 6, 2, 3),
    (3, 6, 3, 2),
    (3, 6, 5),
    (4, 2, 7),
    (4, 3, 6),
    (4, 4, 4),
    (4, 4, 4, 1),
    (6, 2, 6),
}
_PAN_GROUPS = frozenset({(4, 4, 4, 4), (4, 6, 4), (4, 6, 5)})
_HORIZONTAL_SPACE = r"[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]"
_SPACE = re.compile(_HORIZONTAL_SPACE)
_RUN = re.compile(r"\d+(?:(?:" + _HORIZONTAL_SPACE + r"|[-:：‐‑‒–—―−])+\d+)*")
_GROUP = re.compile(r"\d+")
_QUANTITY_GROUP = re.compile(_HORIZONTAL_SPACE + r"+\d{1,2}")
_RECORD = re.compile(r"[\r\n\u2028\u2029;；|,，!?！？]|\.(?=[ \t])")
_CUE = re.compile(
    r"카드[ \t]*(?:번호|결제)|\b(?:card[ \t]+(?:number|no)|pan)\b", re.IGNORECASE
)
_NEGATED_CARD = re.compile(
    r"카드[ \t]*번호(?:는|가|은|이)?[ \t]*(?:아니|아님|아닌|무관)"
)
_ACCOUNT_VALUE_LABEL = re.compile(
    r"(?:계좌(?:[ \t]*번호)?|\b(?:bank[ \t]+)?account(?:[ \t_-]+(?:number|no\.?))?|\bacct)"
    r"[\"']?$",
    re.IGNORECASE,
)
_UNRELATED_FIELD = re.compile(
    r"(?:(?:주문|승인|송장|운송장|배송|상품|예약|시리얼|고객|사번|단말기)"
    r"[ \t]*(?:번호|코드|ID)?|\b(?:sku|model|product|tracking|serial|invoice|batch|order|otp|cvv|pin|id)"
    r"(?:[ \t]+(?:number|no\.?|id|code))?)[ \t]*[:：=]?[ \t]*$",
    re.IGNORECASE,
)
_NON_FINANCIAL_TRAILER = re.compile(
    r"[ \t]*(?:는|은|이|가|을|를)?[ \t]*(?:(?:주문|배송|상품|시리얼|인증|고객|예약|승인)"
    r"[ \t]*(?:코드|번호)|송장)"
)
_LEFT_CHAIN = re.compile(r"\d[ \t]*[:：/‐‑‒–—―−.][ \t]*$")
_RIGHT_CHAIN = re.compile(r"[ \t]*[:：/‐‑‒–—―−.][ \t]*\d")
_EXPIRY = re.compile(
    r"[ \t]+(?:0[1-9]|1[0-2])/[0-9]{2}(?:[0-9]{2})?(?![\dA-Za-z_:/‐‑‒–—―−-]|\.[0-9])"
)
_QUANTITY = re.compile(
    r"(?:자리|번째|번(?:이|째|만|을|요|입)|개|건|회|차|가지|정도|등)(?=$|[^A-Za-z0-9])"
)
_COPULA = re.compile(r"[ \t]*일[ \t]*(?:거|것|듯|까요|지도|수)")
_WORD = re.compile(r"[가-힣A-Za-z][가-힣A-Za-z0-9]{0,34}")
_JOIN = re.compile(r"[ \t\u00a0‐‑-]{1,3}")
_BANK_FOLLOW = re.compile(r"[ \t-]{0,3}([가-힣A-Za-z]{2,30})")
_ORDINARY_WORD = re.compile(
    r"업무|은행업|회사|제품|담당|카드번호|종류|승인번호|회원번호|정보|포인트|관련|거래처"
)
_BANK_ENDING = re.compile(
    r"(?:이|입|으|예|였|인|에|일|맞|라|군|야|아니|되)[가-힣]{0,6}\Z"
)
_STOP_WORD = re.compile(
    r"^(?:그리고|혹시|다음|다시|아니|제가|저는|저희|그럼|그게|그건|이건|이거|"
    r"사용할|보낼|지금|결제할|담당|사용자|고객|예시|테스트|공개|샘플|없는|"
    r"주문|배송|송장|유효기간|계좌|카드번호|번호|확인|또는|아래|위의|먼저|마지막)"
)
_GENERIC = {
    "카드",
    "카드번호",
    "신용카드",
    "체크카드",
    "결제카드",
    "card",
    "cardnumber",
    "신용",
    "체크",
    "결제",
    "법인카드",
}
_PUBLIC_WORDS = {
    "제",
    "저",
    "그",
    "이",
    "또",
    "새",
    "직접",
    "오늘",
    "현재",
    "기존",
    "다른",
    "일반",
    "업무용",
    "이전",
    "확인",
    "있던",
    "쓰던",
    "id",
    "otp",
    "sku",
    "api",
    "pin",
    "sms",
    "cvv",
    "pan",
}
_ISSUER_CODES = {"nh", "kb", "bc", "ibk", "kdb", "bnk", "sc", "citi", "keb", "mg", "sh"}
_TIERS = {
    "골드",
    "실버",
    "블랙",
    "그린",
    "블루",
    "레드",
    "화이트",
    "핑크",
    "퍼플",
    "프리미엄",
    "플래티넘",
    "플래티늄",
    "클래식",
    "비즈니스",
    "체크",
    "신용",
    "법인",
    "diamond",
    "platinum",
    "black",
    "gold",
    "silver",
    "classic",
    "premium",
}
_BRAND_WORD = re.compile(r"[A-Za-z]{2,7}\Z")
_ORDINARY_ENGLISH = re.compile(
    r"(?:an?|and|the|my|our|your|this|use|from|card|on|in|of|to|for|pay)\Z",
    re.IGNORECASE,
)
_KOREAN_WORD = re.compile(r"[가-힣]{3,8}\Z")


def _normalized(value: str) -> str:
    return re.sub(r"[^가-힣a-z0-9]", "", value.lower())


def _identifier_letter(char: str) -> bool:
    return char.isalpha() and not "가" <= char <= "힣"


def _pan_is_valid(parts: list[re.Match[str]]) -> bool:
    digits = "".join(part[0] for part in parts)
    if not digits.isascii():
        digits = "".join(str(decimal(char)) for char in digits)
    return _luhn(digits)


@dataclass(frozen=True, slots=True)
class FinancialSpan:
    start: int
    end: int
    kind: str
    body: tuple[int, int]
    trims_suffix: bool = False
    extends_card: bool = False


@cache
def _names():
    terms = _terms("KR")
    banks = terms["bank"] | terms["bank_alias"]
    issuers = set(banks) | set(terms["card_issuer"]) | set(terms["bank_card_issuer"])
    bank_names = rules._alternatives(set(banks))
    networks = {_normalized(term) for term in terms["card_network"]} | {
        "americanexpress",
        "마스터카드",
        "다이너스카드",
        "비자카드",
        "아멕스카드",
        "유니온페이",
        "master",
        "amex",
    }
    issuer_names = {_normalized(term) for term in issuers} | _ISSUER_CODES
    roles = issuer_names | networks | _TIERS | {"카드", "card", "bank"}
    return (
        re.compile(rf"({bank_names})[ \t\u00a0-]{{0,3}}$", re.IGNORECASE),
        re.compile(bank_names, re.IGNORECASE),
        frozenset(term for term, strong in banks.items() if strong or len(term) >= 4),
        re.compile(rules._alternatives(issuer_names)),
        re.compile(rules._alternatives(networks)),
        re.compile(rf"{rules._alternatives(roles)}+\Z"),
    )


def _bank_cues(text: str, left: int, start: int, end: int, right: int):
    before, bank, strong, *_ = _names()
    prefix = before.search(text, left, start)
    if prefix and prefix.start(1):
        lead = text[prefix.start(1) - 1]
        if (
            lead.isdigit()
            or _identifier_letter(lead)
            or (lead.isalpha() and len(prefix[1]) < 4)
        ):
            prefix = None
    suffix = _BANK_FOLLOW.match(text, end, right) if prefix is None else None
    if suffix is None:
        return prefix, end
    name = bank.match(suffix[1])
    if name is None:
        return prefix, end
    tail = suffix[1][name.end() :]
    boundary = suffix.start(1) + name.end()
    next_number = rules._NUMBER_AFTER.match(text, boundary, right)
    followed_by_quantity = False
    if next_number:
        following = _GROUP.match(text, next_number.end() - 1, right)
        followed_by_quantity = bool(
            following
            and len(following[0]) <= 2
            and _QUANTITY.match(text, following.end(), right)
        )
    if (
        (next_number and not followed_by_quantity)
        or _ORDINARY_WORD.search(tail)
        or tail in {"업", "업종", "집", "팀", "나라"}
        or (
            tail
            and (
                tail.isascii()
                or not (
                    _BANK_ENDING.fullmatch(tail)
                    or re.fullmatch(rules._PARTICLE, tail)
                    or (len(tail) <= 6 and name[0].casefold() in strong)
                )
            )
        )
    ):
        return prefix, end
    return prefix, boundary


def _card_prefix(text: str, left: int, start: int, has_cue: bool) -> int:
    *_, issuer, network, parts = _names()
    stop = start
    while stop > left and text[stop - 1] in " \t\u00a0-":
        stop -= 1
    previous, best = stop, start
    words: list[str] = []
    for word in reversed(list(_WORD.finditer(text, left, stop))[-4:]):
        if previous != word.end() and (
            not words or not _JOIN.fullmatch(text, word.end(), previous)
        ):
            break
        if word.start() and text[word.start() - 1].isalnum():
            break
        previous = word.start()
        raw = word[0]
        name = raw.lower()
        if (
            name in _PUBLIC_WORDS
            or _STOP_WORD.search(name)
            or _ORDINARY_WORD.search(name)
        ):
            break
        if words and name in _GENERIC:
            break
        words.insert(0, raw)
        phrase = _normalized("".join(words))
        if phrase in _GENERIC or len(phrase) > 36:
            continue
        head = issuer.match(phrase)
        network_role = network.search(phrase)
        if parts.fullmatch(phrase) and (head or network_role):
            best = word.start()
        elif len(words) == 1:
            if (has_cue and phrase in _TIERS) or (
                head
                and 1 <= len(phrase) - head.end() <= 7
                and (
                    network_role
                    or re.search(r"[A-Za-z]", raw)
                    and re.search(r"[가-힣]", raw)
                )
            ):
                best = word.start()
        elif (
            len(words) == 2
            and (
                raw.isupper()
                and name in _ISSUER_CODES
                and _KOREAN_WORD.fullmatch(words[1])
                or head
                and network.search(_normalized(words[1]))
                and len(raw) - head.end() <= 7
                or (
                    _BRAND_WORD.fullmatch(raw)
                    and not _ORDINARY_ENGLISH.fullmatch(raw)
                    and network.fullmatch(_normalized(words[1]))
                )
                or (
                    (has_cue or word.start() == left)
                    and issuer.fullmatch(_normalized(raw))
                    and _KOREAN_WORD.fullmatch(words[1])
                )
            )
            or len(words) in {3, 4}
            and (
                issuer.fullmatch(_normalized(words[-2]))
                and re.search(r"[가-힣]", words[-2])
                and network.fullmatch(_normalized(words[-1]))
                and all(
                    _BRAND_WORD.fullmatch(word)
                    and not _ORDINARY_ENGLISH.fullmatch(word)
                    for word in words[:-2]
                )
            )
        ):
            best = word.start()
    return best


def _bounds(text: str, start: int, end: int) -> tuple[int, int]:
    left = max(0, start - 54)
    right = min(len(text), end + 30)
    for boundary in _RECORD.finditer(text, left, start):
        left = boundary.end()
    if boundary := _RECORD.search(text, end, right):
        right = boundary.start()
    return left, right


def declared_account(text: str, start: int) -> bool:
    while start and text[start - 1] in " \t\"'[({":
        start -= 1
    if not start or text[start - 1] not in ":：=＝":
        return False
    start -= 1
    while start and text[start - 1] in " \t":
        start -= 1
    return _ACCOUNT_VALUE_LABEL.search(text, max(0, start - 54), start) is not None


def number_body(text: str, start: int, end: int) -> tuple[int, int]:
    runs = _RUN.finditer(text, start, end)
    first = next(runs, None)
    if first is None:
        return start, end
    second = next(runs, None)
    if second is None:
        return first.span()
    return max(
        chain((first, second), runs),
        key=lambda part: sum(char.isdigit() for char in part[0]),
    ).span()


def span_candidates(text: str, kinds: frozenset[str] | None) -> Iterator[FinancialSpan]:
    account = kinds is None or "ACCOUNT" in kinds
    card = kinds is None or "CARD" in kinds
    for run in _RUN.finditer(text):
        start, full_end = run.span()
        value = run[0]
        if (
            not 10 <= len(value) <= 64
            or rules._UNSUPPORTED_SEPARATOR.search(value)
            or "--" in value
        ):
            continue
        parts = list(_GROUP.finditer(text, start, full_end))
        widths = tuple(len(part[0]) for part in parts)
        length = sum(widths)
        can_shorten = card and len(parts) in {4, 5} and widths[:-1] in _PAN_GROUPS
        if len(widths) > 5 or not (10 <= length <= 19 or can_shorten):
            continue
        end = full_end
        left, right = _bounds(text, start, end)
        prior = text[max(0, start - 1) : start]
        if (
            prior in "./_"
            and prior
            or prior.isdigit()
            or _LEFT_CHAIN.search(text, left, start)
            or _UNRELATED_FIELD.search(text, left, start)
        ):
            continue

        # A proven quantity or valid expiry may follow a complete card number.
        shortened = False
        if can_shorten:
            cut = parts[-2].end()
            quantity = _QUANTITY_GROUP.fullmatch(
                text, cut, full_end
            ) and _QUANTITY.match(text, full_end, right)
            expiry = _EXPIRY.match(text, cut, right)
            if expiry and _identifier_letter(text[expiry.end() : expiry.end() + 1]):
                expiry = None
            if (quantity or expiry) and not _pan_is_valid(parts):
                length -= widths[-1]
                end, widths, shortened = cut, widths[:-1], True
        following = text[end : end + 1]
        if not shortened and (
            following.isdigit()
            or following in {"/", "_"}
            or _identifier_letter(following)
            or _RIGHT_CHAIN.match(text, end, right)
            or _NON_FINANCIAL_TRAILER.match(text, end, right)
        ):
            continue
        if length > 19:
            continue

        explicit_card = bool(
            _CUE.search(text, left, start)
            or rules._CARD_LABEL.search(text, left, start)
        )
        issuer = (
            _card_prefix(text, left, start, explicit_card)
            if card and length >= 14
            else start
        )
        bank, bank_end = (
            _bank_cues(text, left, start, end, right)
            if account and length <= 14
            else (None, end)
        )
        field_end = min(issuer, bank.start(1) if bank else start)
        field = bool(
            rules._ACCOUNT_FIELD.search(text, left, field_end)
        ) or declared_account(text, field_end)
        attached_long_card = bool(
            card
            and 16 < length <= 19
            and widths[:4] == (4, 4, 4, 4)
            and (issuer < start or explicit_card)
            and _pan_is_valid(parts)
        )
        if (
            not (shortened or attached_long_card)
            and "-" in value
            and _SPACE.search(value) is not None
        ):
            continue
        if (prior and (prior in "_-" or _identifier_letter(prior))) and not (
            bank or issuer < start
        ):
            continue

        unrelated = rules._UNRELATED.search(
            text, left, start
        ) or rules._UNRELATED.search(text, end, right)
        has_bank = bank is not None or bank_end > end
        card_shape = widths in _PAN_GROUPS
        account_context = len(widths) >= 3 and rules._ACCOUNT_CONTEXT.search(
            text, left, start
        )
        unit = rules._UNIT.match(text, end, right)
        if (
            card
            and not field
            and not _NEGATED_CARD.search(text, left, start)
            and (not unit or _COPULA.match(text, end, right))
            and (not unrelated or issuer < start or explicit_card)
            and (
                attached_long_card
                or card_shape
                and (explicit_card or issuer < start or not has_bank)
                or length >= 14
                and (explicit_card or issuer < start)
                and (len(widths) == 1 or widths in rules._CARD_GROUPS)
            )
        ):
            yield FinancialSpan(
                issuer, end, "CARD", (start, end), shortened, attached_long_card
            )
        elif (
            account
            and not unit
            and (
                has_bank
                or field
                or (not unrelated and not _ORDINARY_WORD.search(text, left, right))
            )
            and (
                field
                or has_bank
                or account_context
                or (
                    widths in _ACCOUNT_GROUPS
                    and (
                        not rules._RECORD.search(text, max(0, start - 54), start)
                        or rules._ACCOUNT_CONTEXT.search(text, left, right)
                    )
                )
            )
            and length <= 14
            and (
                widths in _ACCOUNT_GROUPS
                or field
                or account_context
                or (has_bank and (len(widths) == 1 or length >= 12))
            )
        ):
            yield FinancialSpan(
                bank.start(1) if bank else start,
                bank_end,
                "ACCOUNT",
                (start, end),
            )
