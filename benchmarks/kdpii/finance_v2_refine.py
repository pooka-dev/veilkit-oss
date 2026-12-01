"""Continue the frozen v2 account and card experiments on new rule candidates."""

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import product

from veilkit import PiiMatch
from veilkit import _financial_recall as rules
from veilkit._detection import _untokenized_ranges
from veilkit._lexicons import _terms

from benchmarks.kdpii.candidate_recall import _DIGITS
from benchmarks.kdpii.evaluate import numeric_core
from benchmarks.kdpii.finance_classification import _EXPIRY
from benchmarks.kdpii.finance_v2 import (
    _MALFORMED_EXPIRY,
    _REJECT_CARD,
    _UNRELATED_FIELD,
    VERSIONS,
    DetectorV2,
    _alternatives,
    _base,
    _extra_patterns,
)

_FINANCE = {"ACCOUNT", "CARD"}
_SEQUENCE = re.compile(r"[0-9]+(?:[- \t\u00a0]+[0-9]+)*")
_FIELD_BREAK = re.compile(r"[\r\n;；|,，!?！？]|\.(?=[ \t])")
_CARD_SIGNAL = re.compile(
    r"카드[ \t]*(?:번호|결제)|\b(?:card[ \t]+(?:number|no)|pan)\b", re.IGNORECASE
)
_BANK_END = re.compile(
    r"(?:으로부터|에서부터|입니까|이었어요|이었습니다|이시죠|이세요|이요|이에요|"
    r"예요|인가요|맞나요|이겠죠|이신가요|인거죠|이구요|이고요|이거든요|이네요|"
    r"이랍니다|이었죠|이야|이라서|이어서|이라구요|이라고요|이라고|입니다만|입니다|"
    r"인데요|인데|이죠|이지만|이든|이랑|으로|에게|까지|부터|에서|로|에|은|는|"
    r"이|가|을|를|와|과|도|의|만|랑|죠|요|야)?(?=$|[^가-힣A-Za-z])"
)
_ACCOUNT_SIGNAL = re.compile(
    r"계좌|예금주|입금|송금|이체|\b(?:acct|account|transfer)\b", re.IGNORECASE
)
_PUBLIC_TIERS = {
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
_PUBLIC_INITIALS = {
    "bc",
    "kb",
    "nh",
    "ibk",
    "kdb",
    "keb",
    "sc",
    "citi",
    "bnk",
    "visa",
    "jcb",
    "amex",
    "mastercard",
    "unionpay",
    "diners",
}
_TOKEN_LEFT = r"(?<![가-힣A-Za-z0-9])"
_GAP = r"[ \t\u00a0-]{0,3}"
_NUMBER_LEFT = re.compile(r"[0-9][ \t]*[:：/‐‑‒–—―−.][ \t]*$")
_NUMBER_RIGHT = re.compile(r"[ \t]*[:：/‐‑‒–—―−.][ \t]*[0-9]")
_ORPHAN_PRODUCT = re.compile(r"카드[ \t]*(?:이름|종류|명|브랜드)[ \t:：=]*$")
_SPACE = re.compile(r"[ \t\u00a0-]+")

BOUNDARY_FOCUS = (
    "v2 기관명 문법과 구간별 유효기간 폴백",
    "은행명 뒤 한국어 조사·종결형 확장",
    "카드사·결제망·등급 조합",
    "영문 약칭과 한글 카드사 명칭 결합",
    "개발셋 반복 카드 상품명",
    "개발셋 카드 상품명과 명시 라벨",
    "공백·하이픈이 섞인 기관명 정규화",
    "문맥이 있는 카드 단독 등급과 넓은 은행 어미",
)
ACCOUNT_FOCUS = (
    "기존 계좌 길이 제한",
    "은행이 붙은 반복 계좌 형태",
    "15~16자리 은행 계좌 후보",
    "명시 계좌 및 15~16자리 은행 후보",
    "강한 은행 및 18자리 상한",
)
CARD_FOCUS = (
    "카드사 또는 명시 라벨",
    "반복되는 카드 전용 형태",
    "등록 카드사의 14~19자리",
    "카드 번호 재판정 및 유효기간 분리",
    "긴 숫자 줄의 독립 후보 복구",
)


@dataclass(frozen=True)
class Trial:
    boundary: int
    account: int
    card: int

    @property
    def focus(self):
        return " / ".join(
            (
                BOUNDARY_FOCUS[self.boundary],
                ACCOUNT_FOCUS[self.account],
                CARD_FOCUS[self.card],
            )
        )


def trials():
    # Try the strongest evidence first, then compare the individual policy interactions.
    boundaries = (5, 3, 1, 4, 2, 6, 7, 0)
    accounts = (2, 1, 3, 0, 4)
    cards = (3, 1, 2, 0, 4)
    return tuple(Trial(*settings) for settings in product(boundaries, accounts, cards))


def _phrase_pattern(terms, normalized):
    if not normalized:
        return _alternatives(terms)
    return "|".join(
        _GAP.join(map(re.escape, _SPACE.split(term)))
        for term in sorted(terms, key=lambda term: (-len(term), term))
        if term
    )


def _compiled_patterns(level, aliases):
    terms = _terms("KR")
    banks = set(terms["bank"]) | set(terms["bank_alias"])
    issuers = set(terms["card_issuer"]) | set(terms["bank_card_issuer"])
    networks = set(terms["card_network"])
    old_bank, old_tail, old_card = _extra_patterns(VERSIONS[19], aliases)
    if not level:
        return old_bank, old_tail, old_card, None
    bank = _phrase_pattern(banks, level >= 6)
    bank_before = re.compile(rf"{_TOKEN_LEFT}({bank}){_GAP}$", re.IGNORECASE)
    ending = _BANK_END.pattern
    if level == 7:
        ending = rf"(?:{ending}|(?=(?:이|입|으|예|였)[가-힣]{{1,4}}(?:$|\W)))"
    bank_after = re.compile(rf"{_GAP}({bank}){ending}", re.IGNORECASE)
    if level == 1:
        return bank_before, bank_after, old_card, None

    issuer = _phrase_pattern(issuers | banks, level >= 6)
    network = _phrase_pattern(networks, level >= 6)
    tier = _phrase_pattern(_PUBLIC_TIERS, level >= 6)
    initial = _phrase_pattern(_PUBLIC_INITIALS, level >= 6)
    acquired = {
        word
        for word, count in aliases.get(("CARD", "before"), {}).items()
        if count >= (2 if level == 4 else 1) and 2 <= len(word) <= 32
    }
    components = [
        rf"(?:{issuer}){_GAP}(?:(?:{tier}){_GAP})?(?:{network}){_GAP}(?:카드)?",
        rf"(?:{issuer}){_GAP}(?:{tier}){_GAP}(?:카드)?",
        rf"(?:{network}){_GAP}(?:{tier}){_GAP}(?:카드)?",
        rf"(?:{issuer}|{network}){_GAP}카드",
    ]
    if level >= 3:
        components.insert(
            0,
            rf"(?:{initial}){_GAP}(?:{issuer})(?:{_GAP}(?:{tier}|{network}))?{_GAP}카드",
        )
    if level >= 4 and acquired:
        components.insert(0, _phrase_pattern(acquired, level >= 6))
    card_before = re.compile(
        rf"{_TOKEN_LEFT}({'|'.join(components)}|"
        + old_card.pattern.removeprefix(r"(?<![가-힣A-Za-z])("),
        old_card.flags,
    )
    product_before = (
        re.compile(rf"{_TOKEN_LEFT}({tier}){_GAP}$", re.IGNORECASE)
        if level >= 5
        else None
    )
    return bank_before, bank_after, card_before, product_before


def _keep_prior(text, matches):
    if not _MALFORMED_EXPIRY.search(text):
        return matches
    # Keep unrelated finance detections when a single malformed expiry is present.
    safe = [
        match
        for match in matches
        if match.kind != "CARD"
        or not _MALFORMED_EXPIRY.match(
            text, numeric_core(text, match.start, match.end)[1]
        )
    ]
    restored = _base(text)
    return sorted(
        set(safe)
        | {
            match
            for match in restored
            if match.kind == "CARD"
            and not any(hit.start < match.end and match.start < hit.end for hit in safe)
        },
        key=lambda hit: hit.start,
    )


class RefinedDetector:
    def __init__(self, trial, shapes, aliases, previous=None):
        self.trial = trial
        self.shapes = shapes
        self.previous = (
            previous
            if previous is not None
            else DetectorV2(VERSIONS[16], shapes, aliases)
        )
        self.bank_before, self.bank_after, self.card_before, self.product_before = (
            _compiled_patterns(trial.boundary, aliases)
        )

    def _bodies(self, text, origin, stop):
        for run in _SEQUENCE.finditer(text, origin, stop):
            start, end = run.span()
            if not 10 <= end - start <= 90:
                continue
            groups = list(_DIGITS.finditer(text, start, end))
            widths = tuple(len(group[0]) for group in groups)
            yield start, end, widths, False
            if self.trial.card >= 3:
                for index, group in enumerate(groups[:-1]):
                    if _EXPIRY.match(text, group.end(), stop):
                        yield start, group.end(), widths[: index + 1], True
                        break
            if self.trial.card != 4 or not 3 <= len(groups) <= 7:
                continue
            for first, last in ((0, len(groups) - 1), (1, len(groups))):
                yield (
                    groups[first].start(),
                    groups[last - 1].end(),
                    widths[first:last],
                    True,
                )

    def _local(self, text, start, end, widths, partial, before, after, old):
        length = sum(widths)
        if not 10 <= length <= 19:
            return None
        left, right = max(before, start - 54), min(after, end + 38)
        for match in _FIELD_BREAK.finditer(text, left, start):
            left = match.end()
        if (match := _FIELD_BREAK.search(text, end, right)) is not None:
            right = match.start()
        prior = text[start - 1] if start else ""
        following = text[end : end + 1]
        if (
            prior in {"/", ".", "_"}
            or prior.isdigit()
            or following in {"/", "_"}
            or following.isdigit()
            or (following.isascii() and following.isalpha())
            or _NUMBER_LEFT.search(text, left, start)
            or _NUMBER_RIGHT.match(text, end, right)
            or _MALFORMED_EXPIRY.match(text, end, right)
            or _UNRELATED_FIELD.search(text, left, start)
        ):
            return None
        issuer = self.card_before.search(text, left, start)
        bank = self.bank_before.search(text, left, start)
        tail = self.bank_after.match(text, end, right)
        if tail and (bank or rules._NUMBER_AFTER.match(text, tail.end(1), right)):
            tail = None
        account_field = rules._ACCOUNT_FIELD.search(
            text, left, issuer.start(1) if issuer else start
        )
        card_field = rules._CARD_LABEL.search(text, left, start)
        account_cue = _ACCOUNT_SIGNAL.search(
            text, left, start
        ) or _ACCOUNT_SIGNAL.search(text, end, right)
        card_cue = _CARD_SIGNAL.search(text, left, start) or _CARD_SIGNAL.search(
            text, end, right
        )
        if not issuer and self.product_before and card_cue:
            issuer = self.product_before.search(text, left, start)
            if issuer and _ORPHAN_PRODUCT.search(text, left, issuer.start(1)):
                issuer = None
        if (prior.isascii() and prior.isalpha() and not (bank or issuer)) or (
            rules._UNRELATED.search(text, left, start)
            and not (card_field or account_field)
        ):
            return None
        if rules._UNIT.match(text, end, right) and not (
            issuer and old and old.kind == "CARD"
        ):
            return None
        if partial and not (issuer or account_field or card_field or bank or tail):
            return None

        layout = self.shapes.get(widths, {})
        card_support = layout.get("CARD", 0)
        account_support = layout.get("ACCOUNT", 0)
        other = layout.get("OTHER", 0)
        card_shape = widths in rules._CARD_GROUPS or (
            length >= 14 and len(widths) == 1 and (issuer or card_field)
        )
        registered_card = bool(
            issuer
            and (not bank or issuer.start(1) < bank.start(1) or "카드" in issuer[1])
        )
        account_affix = bank or tail
        card_layout = (
            self.trial.card >= 1
            and card_support >= 3
            and not (other or account_support)
        )
        issuer_layout = self.trial.card >= 2 and registered_card and 14 <= length <= 19
        priority_card = not _REJECT_CARD.search(text, left, start) and (
            (card_field and 14 <= length <= 19)
            or (registered_card and card_shape)
            or (self.trial.card >= 3 and card_cue and card_shape and not account_affix)
        )
        upper = 14 if self.trial.account < 2 else 16 if self.trial.account < 4 else 18
        learned_account = (
            self.trial.account >= 1
            and account_support >= 2
            and not (card_support or other)
        )
        account_shape = length <= upper and (
            length <= 14
            or learned_account
            or (self.trial.account >= 3 and account_field)
            or (self.trial.account == 4 and account_affix and account_cue)
        )
        if account_field and account_shape:
            kind = "ACCOUNT"
        elif priority_card:
            kind = "CARD"
        elif (
            account_shape
            and account_affix
            and (
                learned_account
                or account_cue
                or (old and old.kind == "ACCOUNT")
                or (
                    self.trial.account >= 2
                    and len(widths) >= 3
                    and length <= 14
                    and not card_support
                )
            )
        ):
            kind = "ACCOUNT"
        elif not account_affix and (card_layout or issuer_layout) and not account_field:
            if not (issuer or card_cue or old or (card_layout and not partial)):
                return None
            kind = "CARD"
        elif old:
            kind = old.kind
        else:
            return None
        if kind == "ACCOUNT":
            return PiiMatch(
                bank.start(1) if bank else start, tail.end(1) if tail else end, kind
            )
        return PiiMatch(issuer.start(1) if issuer else start, end, kind)

    def __call__(self, text):
        prior = _keep_prior(text, self.previous(text))
        if not _DIGITS.search(text):
            return prior
        entries = defaultdict(list)
        fixed = []
        for match in prior:
            if match.kind in _FINANCE:
                entries[numeric_core(text, match.start, match.end)].append(match)
            else:
                fixed.append(match)
        proposals = []
        for origin, stop in _untokenized_ranges(text):
            for start, end, widths, partial in self._bodies(text, origin, stop):
                old = entries.get((start, end), ())
                new = self._local(
                    text,
                    start,
                    end,
                    widths,
                    partial,
                    origin,
                    stop,
                    old[0] if old else None,
                )
                if new and (
                    not partial
                    or old
                    or not any(
                        match.start < new.end and new.start < match.end
                        for match in prior
                    )
                ):
                    proposals.append(((start, end), new))
        for body, new in proposals:
            old = entries.get(body, ())
            if any(match.start < new.end and new.start < match.end for match in fixed):
                continue
            if any(
                match.start < new.end and new.start < match.end
                for numbers, matches in entries.items()
                if numbers != body
                for match in matches
            ):
                continue
            if old and old[0].kind == new.kind:
                new = PiiMatch(
                    min(old[0].start, new.start), max(old[0].end, new.end), new.kind
                )
            entries[body] = [new]
        return sorted(
            fixed + [match for values in entries.values() for match in values],
            key=lambda match: match.start,
        )
