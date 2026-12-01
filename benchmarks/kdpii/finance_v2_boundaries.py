"""Benchmark-only left-card and right-account extensions on the frozen v2.191 detector."""

import re
from dataclasses import dataclass
from itertools import product

from veilkit import PiiMatch
from veilkit import _financial_recall as rules
from veilkit._detection import _untokenized_ranges
from veilkit._lexicons import _terms

from benchmarks.kdpii.candidate_recall import _DIGITS
from benchmarks.kdpii.evaluate import numeric_core
from benchmarks.kdpii.finance_v2 import (
    _MALFORMED_EXPIRY,
    _REJECT_CARD,
    _UNRELATED_FIELD,
)
from benchmarks.kdpii.finance_v2_refine import (
    _ACCOUNT_SIGNAL,
    _CARD_SIGNAL,
    _FIELD_BREAK,
    _NUMBER_LEFT,
    _NUMBER_RIGHT,
    _PUBLIC_INITIALS,
    _PUBLIC_TIERS,
    RefinedDetector,
)
from benchmarks.kdpii.finance_v2_refine import (
    trials as prior_trials,
)

_FROZEN_TRIAL = 191
_PREVIOUS_OFFSET = 21
_BANK_GAP = re.compile(r"[ \t\u00a0-]{0,3}")
_BANK_WORD = re.compile(r"[가-힣A-Za-z]{2,28}")
_ORDINARY_TAIL = re.compile(
    r"업(?:무|종)?$|제품|은행업|서비스|카드|팀|팀장|가족|가게|관련|주문|배송|코드|지점"
)
_DECLENSION = re.compile(
    r"(?:인가(?:요|요만)?|이게|이죠|이시죠|이신가요|이였|일까요|이었|이라고|"
    r"이구[요욤]?|이고[요욤]?|이예요|이에요|이예욤|예요|이여|예욤|이네|이네요|"
    r"이군요|이랍니다|야요|군요|라구요|이던가요|이든가|이라|이랑|이로|이요|"
    r"이옵니다|이겠|입니다|입니|입니까|인[데가]|이야|인거|인데|인걸|이잖|"
    r"맞죠|맞나요|맞아요|맞지|맞던가요|아닌가요|아닐까요|거든요|이라면|에요|이뇨)"
)
_FAMILY_END = re.compile(
    r"(?:이|입|으|예|였|인|에|일|맞|라|군|야|아니|되)[가-힣]{0,6}\Z"
)
_CARD_WORD = re.compile(r"[가-힣A-Za-z][가-힣A-Za-z0-9]{0,30}")
_CARD_JOIN = re.compile(r"[ \t\u00a0‐‑-]{1,3}")
_CONTEXT_LEAD = re.compile(
    r"^(?:그리고|혹시|다음|다시|아니|제가|저는|저희|그럼|그게|그건|이건|이거|"
    r"사용할|보낼|지금|결제할|담당|사용자|고객|예시|테스트|공개|샘플|없는|"
    r"주문|배송|송장|유효기간|계좌|카드번호|확인|또는|아래|위의|먼저|마지막)"
)
_NON_PRODUCT = re.compile(
    r"(?:카드번호|업무|제품|가족|상품코드|포인트|발급신청|보고서|공개용)"
)
_PUBLIC_SUFFIXES = {
    "카드",
    "bank",
    "card",
    "visa",
    "amex",
    "master",
    "mastercard",
    "diners",
    "마스터카드",
    "아멕스카드",
    "다이너스카드",
    "익스프레스",
    "unionpay",
    "아메리칸",
    "유니온",
    "페이",
    "은련",
    "비자카드",
}
_NUMBER_RUN = re.compile(r"[0-9]+(?:[- \t\u00a0]+[0-9]+)*")
_SHAPES = {(4, 4, 4, 4), (4, 6, 4), (4, 6, 5)}
_FINANCE = {"ACCOUNT", "CARD"}

CARD_FOCUS = (
    "등록 발급사·결제망과 카드 접사",
    "개발셋 복합 카드명 포함",
    "발급사 뒤 등급·결제망 조합",
    "강한 발급사 단일 복합어",
    "결제망이 붙은 단일 복합어",
    "앞뒤 기관 단서 사이 상품 수식어",
    "카드 문맥이 있는 단독 상품 수식어",
    "단일 발급사·결제망 확장",
    "기관 단서가 이어지는 여러 어절",
    "등록·복합 카드명 경계 유지",
)
ACCOUNT_FOCUS = (
    "은행명 뒤 기존 경계 유지",
    "은행명 뒤 의문형·구어체",
    "은행명 뒤 활용 계열",
    "번호가 일치하는 강한 은행의 붙임말",
    "약칭을 포함한 문맥 기반 은행 경계",
)
RESCUE_FOCUS = (
    "번호 본체·유형 유지",
    "발급사와 반복 카드 형태 재판정",
    "강한 결제 문맥과 긴 숫자열 분리",
    "명시 카드 문맥의 본체 복구",
)


@dataclass(frozen=True)
class BoundaryTrial:
    card: int
    account: int
    rescue: int

    @property
    def focus(self):
        return " / ".join(
            (
                CARD_FOCUS[self.card],
                ACCOUNT_FOCUS[self.account],
                RESCUE_FOCUS[self.rescue],
            )
        )


def boundary_trials():
    return tuple(
        BoundaryTrial(*options)
        for options in product(
            (5, 4, 3, 8, 2, 7, 6, 1, 0, 9), (4, 3, 2, 1, 0), (3, 2, 1, 0)
        )
    )


def frozen_v2191(features):
    return RefinedDetector(prior_trials()[_FROZEN_TRIAL - _PREVIOUS_OFFSET], *features)


def _normalize(value):
    return re.sub(r"[^가-힣a-z0-9]", "", value.lower())


def _alt(words):
    return "|".join(sorted(words, key=lambda word: (-len(word), word)))


class BoundaryLexicon:
    def __init__(self, aliases):
        terms = _terms("KR")
        self.banks = set(terms["bank"]) | set(terms["bank_alias"])
        self.strong_banks = {
            word
            for word in self.banks
            if len(word) >= 3
            or word in {"국민", "농협", "신한", "기업", "시티", "씨티"}
        }
        strong = {word for word in self.banks if len(word) >= 3}
        issuers = {
            _normalize(word)
            for word in strong
            | set(terms["card_issuer"])
            | set(terms["bank_card_issuer"])
        }
        networks = {
            _normalize(word) for word in set(terms["card_network"]) | _PUBLIC_SUFFIXES
        }
        tiers = {_normalize(word) for word in _PUBLIC_TIERS}
        initials = set(_PUBLIC_INITIALS) - {"bc"}
        self.learned = {
            _normalize(word) for word in aliases.get(("CARD", "before"), {})
        }
        self.issuer = re.compile(rf"(?:{_alt(issuers)})")
        self.network = re.compile(rf"(?:{_alt(networks)})")
        self.network_tail = re.compile(rf"(?:{_alt(networks)})\Z")
        self.parts = re.compile(
            rf"(?:{_alt(issuers | networks | tiers | initials)})+\Z"
        )
        self.known_tier = tiers
        self.bank_word = re.compile(rf"(?:{_alt(self.banks)})", re.IGNORECASE)
        self.short_leads = {
            "제",
            "저",
            "그",
            "이",
            "또",
            "새",
            "제로",
            "직접",
            "오늘",
            "현재",
            "기존",
            "다른",
            "일반",
            "업무용",
        }

    def account_right(self, text, end, limit, level, bank_context):
        if not level or limit <= end:
            return end
        head = _BANK_GAP.match(text, end, limit).end()
        word = _BANK_WORD.match(text, head, limit)
        if word is None:
            return end
        value = word[0].lower()
        for bank in sorted(self.banks, key=lambda term: (-len(term), term)):
            if not value.startswith(bank):
                continue
            tail = value[len(bank) :]
            boundary = head + len(bank)
            if rules._NUMBER_AFTER.match(text, boundary, limit):
                return end
            if not tail:
                return boundary
            if _ORDINARY_TAIL.search(tail) or not tail.isalpha() or tail.isascii():
                return end
            if _DECLENSION.match(tail) or (level >= 2 and _FAMILY_END.fullmatch(tail)):
                return boundary
            if level >= 3 and bank in self.strong_banks and len(tail) <= 6:
                return boundary
            if level == 4 and bank in self.banks and (len(tail) <= 4 or bank_context):
                return boundary
            return end
        return end

    def card_left(self, text, origin, body, level, card_context):
        stop = body
        while stop > origin and text[stop - 1] in " \t\u00a0-":
            stop -= 1
        if stop == origin:
            return None
        words = list(_CARD_WORD.finditer(text, origin, stop))
        if not words or words[-1].end() != stop:
            return None
        best = None
        tokens = []
        previous = stop
        for word in reversed(words[-4:]):
            if previous != word.end() and not _CARD_JOIN.fullmatch(
                text, word.end(), previous
            ):
                break
            if word.start() == origin and origin and text[origin - 1].isalnum():
                break
            previous = word.start()
            token = word[0].lower()
            if (
                _CONTEXT_LEAD.search(token)
                or token in self.short_leads
                or _NON_PRODUCT.search(token)
            ):
                break
            tokens.insert(0, token)
            joined = _normalize("".join(tokens))
            if len(joined) > 34:
                break
            issuer = self.issuer.search(joined)
            network = self.network.search(joined)
            first_issuer = self.issuer.match(joined)
            first_network = self.network.match(joined)
            anchored = bool(first_issuer or first_network)
            parsed = self.parts.fullmatch(joined)
            backed = issuer or network
            right_signal = bool(self.network_tail.search(joined))
            if level == 9:
                valid = bool(parsed and backed and len(tokens) == 1)
            elif (
                parsed
                and backed
                or level >= 1
                and joined in self.learned
                and (backed or card_context)
                or level >= 2
                and anchored
                and right_signal
            ):
                valid = True
            elif level in {3, 4, 5, 6, 7, 8} and len(tokens) == 1:
                valid = bool(
                    (first_issuer and len(joined) - first_issuer.end() <= 10)
                    or (level >= 4 and right_signal and len(joined) >= 4)
                    or (level >= 7 and issuer and len(joined) - issuer.end() <= 4)
                    or (level >= 6 and card_context and joined in self.known_tier)
                )
            elif level >= 5 and len(tokens) <= 4:
                valid = bool(
                    (first_issuer and self.network.search(joined, first_issuer.end()))
                    or (level >= 8 and anchored and backed and card_context)
                )
            else:
                valid = False
            if valid:
                best = word.start()
        return best


def _scope(text, lower, upper, start, end):
    left, right = max(lower, start - 52), min(upper, end + 30)
    for hit in _FIELD_BREAK.finditer(text, left, start):
        left = hit.end()
    if (hit := _FIELD_BREAK.search(text, end, right)) is not None:
        right = hit.start()
    return left, right


class BoundaryDetector:
    def __init__(self, trial, source, lexicon):
        self.trial = trial
        self.source = source
        self.lexicon = lexicon

    def _extent(self, text, match, first, last):
        start, end = numeric_core(text, match.start, match.end)
        left, right = _scope(text, first, last, start, end)
        if match.kind == "ACCOUNT":
            if match.start == start and self.trial.account:
                room = text[end:right]
                context = bool(_ACCOUNT_SIGNAL.search(text, left, right))
                if room and not rules._UNRELATED.search(room):
                    boundary = self.lexicon.account_right(
                        text, end, right, self.trial.account, context
                    )
                    return PiiMatch(match.start, max(match.end, boundary), match.kind)
        elif match.kind == "CARD":
            if _REJECT_CARD.search(text, left, start) or _MALFORMED_EXPIRY.match(
                text, end, right
            ):
                return match
            if rules._UNRELATED.search(text, left, start) or rules._UNRELATED.search(
                text, end, right
            ):
                return match
            context = bool(_CARD_SIGNAL.search(text, left, right))
            boundary = self.lexicon.card_left(
                text, left, start, self.trial.card, context
            )
            if boundary is not None and boundary < match.start:
                return PiiMatch(boundary, match.end, match.kind)
        return match

    def _new_cards(self, text, origin, stop):
        level = self.trial.rescue
        if not level:
            return
        for chain in _NUMBER_RUN.finditer(text, origin, stop):
            start, end = chain.span()
            if not 14 <= end - start <= (88 if level >= 2 else 32):
                continue
            groups = list(_DIGITS.finditer(text, start, end))
            lengths = tuple(len(group[0]) for group in groups)
            windows = (
                [(0, len(groups))]
                if level == 1
                else [
                    (at, at + size)
                    for at in range(len(groups))
                    for size in (3, 4)
                    if at + size <= len(groups)
                ]
            )
            for first, last in windows:
                if lengths[first:last] not in _SHAPES:
                    continue
                left, right = groups[first].start(), groups[last - 1].end()
                before, after = _scope(text, origin, stop, left, right)
                if (
                    _NUMBER_LEFT.search(text, before, left)
                    or _NUMBER_RIGHT.match(text, right, after)
                    or _REJECT_CARD.search(text, before, left)
                    or _MALFORMED_EXPIRY.match(text, right, after)
                    or _UNRELATED_FIELD.search(text, before, left)
                    or rules._UNRELATED.search(text, before, after)
                    or rules._UNIT.match(text, right, after)
                    or text[max(origin, left - 1) : left] in {"/", ".", "_"}
                    or text[right : right + 1] in {"/", ".", "_"}
                ):
                    continue
                context = bool(_CARD_SIGNAL.search(text, before, after))
                issuer = self.lexicon.card_left(
                    text, before, left, self.trial.card, context
                )
                whole = (first, last) == (0, len(groups))
                if not whole and not (level >= 2 and issuer is not None and context):
                    continue
                if rules._ACCOUNT_FIELD.search(
                    text, before, issuer if issuer is not None else left
                ):
                    continue
                if issuer is not None or (level >= 3 and whole and context):
                    yield PiiMatch(
                        issuer if issuer is not None else left, right, "CARD"
                    )

    def __call__(self, text):
        previous = self.source(text)
        if not _DIGITS.search(text):
            return previous
        result = list(previous)
        for first, last in _untokenized_ranges(text):
            for index, match in enumerate(result):
                if (
                    match.kind not in _FINANCE
                    or not first <= match.start < match.end <= last
                ):
                    continue
                extended = self._extent(text, match, first, last)
                low = result[index - 1].end if index else first
                high = result[index + 1].start if index + 1 < len(result) else last
                if low <= extended.start and extended.end <= high:
                    result[index] = extended
            for candidate in self._new_cards(text, first, last):
                overlaps = [
                    (index, hit)
                    for index, hit in enumerate(result)
                    if hit.start < candidate.end and candidate.start < hit.end
                ]
                if not overlaps:
                    result.append(candidate)
                elif len(overlaps) == 1:
                    index, old = overlaps[0]
                    if (
                        old.kind == "ACCOUNT"
                        and numeric_core(text, old.start, old.end)
                        == numeric_core(text, candidate.start, candidate.end)
                        and candidate.start < old.start
                        and not _ACCOUNT_SIGNAL.search(
                            text, old.end, min(last, old.end + 12)
                        )
                    ):
                        result[index] = candidate
            result.sort(key=lambda hit: hit.start)
        return result
