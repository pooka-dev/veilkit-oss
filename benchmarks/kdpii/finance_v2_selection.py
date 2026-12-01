"""Select finance spans while keeping generic card labels outside the mask."""

import re
from dataclasses import dataclass
from itertools import product

from veilkit import PiiMatch
from veilkit import _financial_recall as rules
from veilkit._detection import _untokenized_ranges
from veilkit._lexicons import _terms

from benchmarks.kdpii.candidate_recall import _DIGITS
from benchmarks.kdpii.evaluate import numeric_core
from benchmarks.kdpii.finance_classification import _COPULA
from benchmarks.kdpii.finance_v2 import (
    _MALFORMED_EXPIRY,
    _REJECT_CARD,
    _UNRELATED_FIELD,
)
from benchmarks.kdpii.finance_v2_boundaries import (
    _CARD_JOIN,
    _CARD_WORD,
    _CONTEXT_LEAD,
    _NON_PRODUCT,
    _NUMBER_RUN,
    _PUBLIC_SUFFIXES,
    _SHAPES,
    BoundaryDetector,
    BoundaryLexicon,
    BoundaryTrial,
    _alt,
    _normalize,
    _scope,
    frozen_v2191,
)
from benchmarks.kdpii.finance_v2_refine import (
    _ACCOUNT_SIGNAL,
    _CARD_SIGNAL,
    _PUBLIC_INITIALS,
    _PUBLIC_TIERS,
)

_LABEL_WORDS = {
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
_ISSUER_ROLE = {
    "nh",
    "kb",
    "bc",
    "ibk",
    "kdb",
    "bnk",
    "sc",
    "citi",
    "keb",
    "mg",
    "sh",
}
_NETWORK_PRODUCT = {
    "카드",
    "card",
    "bank",
    "마스터",
    "비자",
    "마스터카드",
    "비자카드",
    "아멕스",
    "현금카드",
    "유니온페이",
    "체크카드",
    "익스프레스",
    "americanexpress",
}
_BAD_AFFIX = re.compile(
    r"업무|회사|제품|담당|카드번호|종류|승인번호|회원번호|정보|포인트|관련|거래처"
)
_PUBLIC_AFTER = re.compile(
    r"^[ \t]*(?:는|은|이|가|을|를)?[ \t]*(?:(?:주문|배송|상품|시리얼|인증|고객|예약|승인)[ \t]*(?:코드|번호)|송장)"
)
_BAD_CONTEXT = re.compile(
    r"(?:주문|송장|운송장|배송|상품|예약|시리얼|승인|고객)[ \t]*(?:번호|코드|ID)?[ \t]*[:：=]?[ \t]*$",
    re.IGNORECASE,
)
_ACRONYM = re.compile(r"(?:[A-Z]{2,5}|[A-Za-z]{2,4}[0-9]{1,2})\Z")
_NUMERIC_CONNECTOR = re.compile(r"\d[ \t]*[:：/‐‑‒–—―−.][ \t]*$")
_AFTER_CONNECTOR = re.compile(r"[ \t]*[:：/‐‑‒–—―−.][ \t]*\d")
_FOREIGN_IDENTIFIER = re.compile(r"[A-Za-z_][ \t-]{0,2}$")
_SEPARATORS = " \t\u00a0-"
_FINANCE = {"ACCOUNT", "CARD"}

_CARD_FOCUS = (
    "일반 카드 라벨 제외와 등록 조합",
    "은행 약칭을 발급사 단서로 사용",
    "개발셋 복합 상품명 및 국내 기관",
    "대문자 약칭이 붙은 결제망",
    "영문 약칭이 결합된 한글 카드명",
    "발급사와 결제망 사이 상품명",
    "명시 카드 문맥에서 상품명 한 단어",
    "발급사·결제망 여러 어절 조합",
    "발급사 앞 영문 공동 브랜드",
    "부근 카드 단서의 대문자·혼합 상품명",
)
_NUMBER_FOCUS = (
    "동결 탐지의 번호 유지",
    "등록 발급사가 붙은 독립 카드 번호",
    "반복 카드 형태와 명시 카드 문맥",
    "충돌 없는 반복 카드 형태",
    "긴 숫자열의 구획과 반복 카드 형태",
)
_ACCOUNT_FOCUS = (
    "이전 계좌 뒤쪽 개선 유지",
    "등록 은행명으로 계좌 앞 경계 보완",
    "등록 은행명과 반복 계좌 형태로 미탐 복구",
    "강한 은행명과 제한된 숫자 길이로 미탐 복구",
)


@dataclass(frozen=True)
class Selection:
    card: int
    number: int
    account: int

    @property
    def focus(self):
        return " / ".join(
            (
                _CARD_FOCUS[self.card],
                _NUMBER_FOCUS[self.number],
                _ACCOUNT_FOCUS[self.account],
            )
        )


def selections():
    return tuple(
        Selection(*values)
        for values in product(
            (8, 7, 5, 4, 3, 2, 1, 9, 6, 0), (2, 4, 3, 1, 0), (2, 3, 1, 0)
        )
    )


def previous_v2401(features, prior=None):
    return BoundaryDetector(
        BoundaryTrial(9, 4, 3),
        prior if prior is not None else frozen_v2191(features),
        BoundaryLexicon(features[1]),
    )


class FinanceNames:
    def __init__(self, aliases):
        terms = _terms("KR")
        all_banks = set(terms["bank"]) | set(terms["bank_alias"])
        direct_issuers = set(terms["card_issuer"]) | set(terms["bank_card_issuer"])
        self.known_banks = re.compile(
            rf"({_alt(all_banks)})[ \t\u00a0-]{{0,3}}\Z", re.IGNORECASE
        )
        self.right = BoundaryLexicon(aliases)
        self.issuer = {
            _normalize(word) for word in all_banks | direct_issuers | _ISSUER_ROLE
        }
        self.preferred = {_normalize(word) for word in direct_issuers} | _ISSUER_ROLE
        nets = {
            _normalize(word) for word in set(terms["card_network"]) | _PUBLIC_SUFFIXES
        }
        tiers = {_normalize(word) for word in _PUBLIC_TIERS}
        self.old_parts = re.compile(
            rf"(?:{_alt(self.preferred | {word for word in self.issuer if len(word) >= 3} | nets | tiers)})+\Z"
        )
        self.parts = re.compile(
            rf"(?:{_alt(self.issuer | nets | tiers | _PUBLIC_INITIALS)})+\Z"
        )
        self.issuer_head = re.compile(rf"(?:{_alt(self.issuer)})")
        self.network_role = re.compile(rf"(?:{_alt(nets - _LABEL_WORDS)})")
        self.network_tail = re.compile(rf"(?:{_alt(nets | _NETWORK_PRODUCT)})\Z")
        self.products = {
            _normalize(term) for term in aliases.get(("CARD", "before"), {})
        } | tiers
        self.short_public = self.right.short_leads | {
            "다음",
            "이전",
            "확인",
            "있던",
            "쓰던",
        }

    def bank_left(self, text, first, end):
        hit = self.known_banks.search(text, first, end)
        if hit is None:
            return None
        word = hit[1]
        before = text[hit.start(1) - 1] if hit.start(1) else ""
        if before.isalnum() and (len(word) < 4 or before.isascii()):
            return None
        if word.lower() in {"우리", "하나", "산업", "기업", "부산", "국민"}:
            return None
        return hit

    def card_prefix(self, text, first, body, level, context):
        stop = body
        while stop > first and text[stop - 1] in _SEPARATORS:
            stop -= 1
        spans = list(_CARD_WORD.finditer(text, first, stop))
        if not spans or spans[-1].end() != stop:
            return None
        last = stop
        parts = []
        best = None
        for word in reversed(spans[-4:]):
            if word.end() != last and not _CARD_JOIN.fullmatch(text, word.end(), last):
                break
            raw = word[0]
            normalized = _normalize(raw)
            if (
                _CONTEXT_LEAD.search(normalized)
                or _NON_PRODUCT.search(normalized)
                or _BAD_AFFIX.search(normalized)
                or normalized in self.short_public
            ):
                break
            last = word.start()
            parts.insert(0, raw)
            joined = _normalize("".join(parts))
            if len(joined) > 35 or joined in _LABEL_WORDS:
                continue
            parsed = (self.parts if level else self.old_parts).fullmatch(joined)
            issuer = self.issuer_head.match(joined)
            network = self.network_role.search(joined)
            network_end = self.network_tail.search(joined)
            is_preferred = normalized in self.preferred
            if (
                parsed
                and (issuer or network)
                and (len(parts) == 1 or level >= 7 or (issuer and network))
                or level >= 2
                and joined in self.products
                and context
            ):
                best = word.start()
            elif (
                level >= 3
                and len(parts) >= 2
                and _ACRONYM.fullmatch(raw)
                and network_end
            ):
                if level >= 8 or context or len(parts) == 2:
                    best = word.start()
            elif level >= 4 and len(parts) == 1 and issuer:
                rest = joined[issuer.end() :]
                if 1 <= len(rest) <= 7 and (mixed(raw) or network_end):
                    best = word.start()
            elif (
                level >= 5
                and len(parts) <= 4
                and issuer
                and network_end
                and (context or is_preferred)
                or level in {6, 9}
                and len(parts) == 1
                and context
                and (_ACRONYM.fullmatch(raw) or mixed(raw))
            ):
                best = word.start()
        return best


def mixed(text):
    return any(char.isascii() and char.isalpha() for char in text) and any(
        "가" <= char <= "힣" for char in text
    )


def _bad_right(text, end, limit):
    char = text[end : end + 1]
    return bool(
        char and (char.isdigit() or (char.isascii() and char.isalpha()) or char in "_/")
    ) or bool(_AFTER_CONNECTOR.match(text, end, limit))


def _cards(text, first, last, selection, names, shapes):
    level = selection.number
    if not level:
        return
    for chain in _NUMBER_RUN.finditer(text, first, last):
        if not 14 <= chain.end() - chain.start() <= 88:
            continue
        groups = list(_DIGITS.finditer(text, *chain.span()))
        widths = tuple(len(group[0]) for group in groups)
        windows = (
            [(0, len(groups))]
            if level < 4
            else (
                (i, i + size)
                for i in range(len(groups))
                for size in (3, 4)
                if i + size <= len(groups)
            )
        )
        for a, b in windows:
            shape = widths[a:b]
            if shape not in _SHAPES:
                continue
            start, end = groups[a].start(), groups[b - 1].end()
            left, right = _scope(text, first, last, start, end)
            if (
                _NUMERIC_CONNECTOR.search(text, left, start)
                or _bad_right(text, end, right)
                or _MALFORMED_EXPIRY.match(text, end, right)
                or _PUBLIC_AFTER.match(text, end, right)
                or _REJECT_CARD.search(text, left, start)
                or text[max(first, start - 1) : start] in {"_", "/", "."}
            ):
                continue
            context = bool(_CARD_SIGNAL.search(text, left, right))
            issuer = names.card_prefix(text, left, start, selection.card, context)
            scope_end = issuer if issuer is not None else start
            if (
                rules._ACCOUNT_FIELD.search(text, left, scope_end)
                or _UNRELATED_FIELD.search(text, left, scope_end)
                or _BAD_CONTEXT.search(text, left, scope_end)
                or (issuer is None and _FOREIGN_IDENTIFIER.search(text, left, start))
                or (
                    rules._UNIT.match(text, end, right)
                    and not (issuer is not None and _COPULA.match(text, end, right))
                )
            ):
                continue
            shape_info = shapes.get(shape, {})
            shape_clear = shape_info.get("CARD", 0) >= 8 and not shape_info.get(
                "ACCOUNT", 0
            )
            whole = (a, b) == (0, len(groups))
            if (
                not whole
                and not (issuer is not None and context)
                or issuer is None
                and not (level >= 2 and context or level >= 3 and whole and shape_clear)
                or issuer is None
                and rules._UNRELATED.search(text, left, right)
            ):
                continue
            yield PiiMatch(scope_end, end, "CARD")


class SelectionDetector:
    def __init__(self, selection, source, shapes, names):
        self.selection = selection
        self.source = source
        self.shapes = shapes
        self.names = names

    def _replace(self, text, item, first, last):
        start, end = numeric_core(text, item.start, item.end)
        left, right = _scope(text, first, last, start, end)
        if item.kind == "ACCOUNT":
            if item.start != start:
                return item
            room = text[end:right]
            context = bool(_ACCOUNT_SIGNAL.search(text, left, right))
            boundary = end
            tail_word = _CARD_WORD.search(room)
            if not rules._UNRELATED.search(room) and not (
                tail_word and _BAD_AFFIX.search(tail_word[0])
            ):
                boundary = self.names.right.account_right(text, end, right, 4, context)
            bank = (
                self.names.bank_left(text, left, start)
                if self.selection.account and boundary == end and item.end == end
                else None
            )
            return PiiMatch(
                bank.start() if bank else start, max(item.end, boundary), item.kind
            )
        if (
            _REJECT_CARD.search(text, left, start)
            or _PUBLIC_AFTER.match(text, end, right)
            or _BAD_CONTEXT.search(text, left, start)
        ):
            return item
        context = bool(_CARD_SIGNAL.search(text, left, right))
        prefix = self.names.card_prefix(text, left, start, self.selection.card, context)
        if prefix is not None and prefix < item.start:
            return PiiMatch(prefix, item.end, item.kind)
        return item

    def _accounts(self, text, first, stop):
        if self.selection.account < 2:
            return
        for body in _NUMBER_RUN.finditer(text, first, stop):
            start, end = body.span()
            if not 11 <= end - start <= 24 or _bad_right(text, end, stop):
                continue
            groups = tuple(
                len(group[0]) for group in _DIGITS.finditer(text, start, end)
            )
            if not 10 <= sum(groups) <= 15 or len(groups) not in {3, 4}:
                continue
            stats = self.shapes.get(groups, {})
            if stats.get("CARD") or (
                self.selection.account == 2 and stats.get("ACCOUNT", 0) < 2
            ):
                continue
            left, right = _scope(text, first, stop, start, end)
            bank = self.names.bank_left(text, left, start)
            if (
                bank
                and len(bank[1]) >= 4
                and not _PUBLIC_AFTER.match(text, end, right)
                and not _BAD_CONTEXT.search(text, left, bank.start())
                and not _CARD_SIGNAL.search(text, bank.start(), right)
                and not rules._UNIT.match(text, end, right)
            ):
                yield PiiMatch(bank.start(), end, "ACCOUNT")

    def __call__(self, text):
        prior = self.source(text)
        if not _DIGITS.search(text):
            return prior
        result = list(prior)
        for first, last in _untokenized_ranges(text):
            for index, item in enumerate(result):
                if (
                    item.kind not in _FINANCE
                    or not first <= item.start < item.end <= last
                ):
                    continue
                extended = self._replace(text, item, first, last)
                lower = result[index - 1].end if index else first
                upper = result[index + 1].start if index + 1 < len(result) else last
                if lower <= extended.start and extended.end <= upper:
                    result[index] = extended
            for candidate in _cards(
                text, first, last, self.selection, self.names, self.shapes
            ):
                overlap = [
                    (i, match)
                    for i, match in enumerate(result)
                    if match.start < candidate.end and candidate.start < match.end
                ]
                if not overlap:
                    result.append(candidate)
                elif len(overlap) == 1:
                    index, match = overlap[0]
                    if (
                        match.kind == "ACCOUNT"
                        and candidate.start <= match.start
                        and candidate.end == match.end
                        and candidate.start
                        < numeric_core(text, match.start, match.end)[0]
                    ):
                        result[index] = candidate
            for candidate in self._accounts(text, first, last):
                if not any(
                    hit.start < candidate.end and candidate.start < hit.end
                    for hit in result
                ):
                    result.append(candidate)
            result.sort(key=lambda hit: hit.start)
        return result
