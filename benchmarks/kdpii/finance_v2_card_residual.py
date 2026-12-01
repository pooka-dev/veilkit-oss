"""Resolve card affiliation and detached numeric suffixes after v2.461."""

import re
from dataclasses import dataclass
from itertools import product

from veilkit import PiiMatch
from veilkit import _financial_recall as rules
from veilkit._detection import _untokenized_ranges

from benchmarks.kdpii.candidate_recall import _DIGITS
from benchmarks.kdpii.evaluate import numeric_core
from benchmarks.kdpii.finance_v2 import _MALFORMED_EXPIRY, _REJECT_CARD
from benchmarks.kdpii.finance_v2_boundaries import (
    _CARD_JOIN,
    _CARD_WORD,
    _NUMBER_RUN,
    _scope,
)
from benchmarks.kdpii.finance_v2_refine import _CARD_SIGNAL
from benchmarks.kdpii.finance_v2_selection import (
    _BAD_AFFIX,
    _BAD_CONTEXT,
    _ISSUER_ROLE,
    _LABEL_WORDS,
    _PUBLIC_AFTER,
    _SEPARATORS,
    Selection,
    SelectionDetector,
    _bad_right,
    _normalize,
)

_TEXTUAL_TRAILER = re.compile(
    r"(?:자리|번째|번(?:이|째|만|을|요|입)|개|건|회|차|가지|정도|등)(?=$|[^A-Za-z0-9])"
)
_COPULA = re.compile(r"일[ \t]*(?:거|것|듯|까요|지도|수)")
_DETACHED_GROUP = re.compile(r"[ \t]+[0-9]{1,2}(?=[가-힣])")
_VENDOR_WORD = re.compile(r"[A-Za-z]{2,7}\Z")
_ARTICLE = re.compile(
    r"(?:a|an|and|the|my|our|your|this|use|from|card|on|in|of|to|for|pay|otp|id)\Z",
    re.IGNORECASE,
)
_PUBLIC_ACRONYMS = {"id", "otp", "sku", "api", "pin", "sms", "cvv", "pan"}
_KOREAN_WORD = re.compile(r"[가-힣]{3,8}\Z")
_CANONICAL = (4, 4, 4, 4)

PREFIX_FOCUS = (
    "동결한 카드 앞 경계 유지",
    "국내 발급사 영문 약칭과 한글 설명",
    "복합 발급사명과 결제망",
    "한국 카드사 앞 영문 공동 브랜드",
    "두 어절 영문 약칭과 카드사 조합",
    "국내 약칭과 복합 발급사 조합",
    "국내 약칭 및 공동 브랜드",
    "공동 브랜드·국내 약칭·복합 발급사",
)
NUMBER_FOCUS = (
    "번호 본체 유지",
    "번호 뒤 공개 수량 단위 분리",
    "발급사가 있는 번호의 한 자리 후행 값",
    "번호 뒤 짧은 값과 한국어 서술형 분리",
)
GUARD_FOCUS = (
    "등록 발급사 단서",
    "등록 발급사 또는 카드 문맥",
    "등록 발급사 또는 독립된 하이픈 형태",
)


@dataclass(frozen=True)
class CardRepair:
    prefix: int
    body: int
    guard: int

    @property
    def focus(self):
        return " / ".join(
            (
                PREFIX_FOCUS[self.prefix],
                NUMBER_FOCUS[self.body],
                GUARD_FOCUS[self.guard],
            )
        )


def repairs():
    return tuple(
        CardRepair(*args)
        for args in product((7, 5, 6, 1, 2, 3, 4, 0), (3, 2, 1, 0), (2, 1, 0))
    )


def reference_v2461(frozen, shapes, names):
    return SelectionDetector(Selection(5, 2, 2), frozen, shapes, names)


class CardResidualDetector:
    def __init__(self, repair, reference, names):
        self.repair = repair
        self.reference = reference
        self.names = names

    def _prefix(self, text, left, start, current, right):
        level = self.repair.prefix
        if not level or _REJECT_CARD.search(text, left, start):
            return current
        if _PUBLIC_AFTER.match(text, right, len(text)):
            return current
        stop = start
        while stop > left and text[stop - 1] in _SEPARATORS:
            stop -= 1
        words = list(_CARD_WORD.finditer(text, left, stop))[-4:]
        if not words or words[-1].end() != stop:
            return current
        whole = []
        previous = stop
        for word in reversed(words):
            if previous != word.end() and not _CARD_JOIN.fullmatch(
                text, word.end(), previous
            ):
                break
            if word.start() and text[word.start() - 1].isalnum():
                break
            previous = word.start()
            if _BAD_AFFIX.search(word[0]) or word[0].lower() in _PUBLIC_ACRONYMS:
                break
            whole.insert(0, word[0])
            if len(whole) < 2:
                continue
            head, rest = whole[0], _normalize("".join(whole[1:]))
            joined = _normalize("".join(whole))
            if (
                joined in _LABEL_WORDS
                or len(joined) > 36
                or _BAD_CONTEXT.search(text, left, word.start())
            ):
                continue
            issuer = self.names.issuer_head.match(_normalize(head))
            known_tail = self.names.network_role.search(rest)
            if (
                level in {1, 5, 6, 7}
                and len(whole) == 2
                and (
                    head.isupper()
                    and head.lower() in _ISSUER_ROLE
                    and _KOREAN_WORD.fullmatch(whole[1])
                    and whole[1] not in self.names.short_public
                )
            ):
                current = min(current, word.start())
            if level in {2, 5, 7} and len(whole) == 2 and issuer and known_tail:
                extra = _normalize(head)[issuer.end() :]
                if 1 <= len(extra) <= 7 and not _BAD_AFFIX.search(extra):
                    current = min(current, word.start())
            if level in {3, 4, 6, 7} and len(whole) in {3, 4}:
                vendor = whole[:-2]
                bank, network = whole[-2:]
                if (
                    len(vendor) in ({1, 2} if level >= 4 else {1})
                    and all(
                        _VENDOR_WORD.fullmatch(word) and not _ARTICLE.fullmatch(word)
                        for word in vendor
                    )
                    and re.search(r"[가-힣]", bank)
                    and self.names.issuer_head.fullmatch(_normalize(bank))
                    and self.names.network_role.fullmatch(_normalize(network))
                ):
                    current = min(current, word.start())
        return current

    def _body_replacements(self, text, first, last):
        if not self.repair.body:
            return
        for run in _NUMBER_RUN.finditer(text, first, last):
            if not 19 <= run.end() - run.start() <= 26:
                continue
            groups = list(_DIGITS.finditer(text, *run.span()))
            widths = tuple(len(group[0]) for group in groups)
            start, end = run.span()
            if widths[:4] != _CANONICAL or len(widths) not in {4, 5}:
                continue
            card_end = groups[3].end()
            left, right = _scope(text, first, last, start, end)
            if (
                _REJECT_CARD.search(text, left, start)
                or _BAD_CONTEXT.search(text, left, start)
                or _PUBLIC_AFTER.match(text, end, right)
                or _MALFORMED_EXPIRY.match(text, card_end, right)
                or _bad_right(text, end, right)
                or rules._ACCOUNT_FIELD.search(text, left, start)
            ):
                continue
            explicit = bool(_CARD_SIGNAL.search(text, left, right))
            prefix = self.names.card_prefix(text, left, start, 5, explicit)
            hyphen = text[start:card_end].count("-") == 3
            evidence = (
                prefix is not None
                or (self.repair.guard >= 1 and explicit)
                or (
                    self.repair.guard == 2
                    and hyphen
                    and not rules._UNRELATED.search(text, left, right)
                )
            )
            if not evidence:
                continue
            if len(widths) == 5:
                detached = _DETACHED_GROUP.match(text, card_end, right)
                if detached is None or detached.end() != end:
                    continue
            if len(widths) == 5 and not (
                _TEXTUAL_TRAILER.match(text, end, right)
                or (self.repair.body >= 2 and widths[-1] == 1 and prefix is not None)
                or (self.repair.body == 3 and widths[-1] == 1 and hyphen)
            ):
                continue
            if len(widths) == 4 and not (
                self.repair.body == 3 and _COPULA.match(text, end, right)
            ):
                continue
            yield (
                start,
                end,
                PiiMatch(prefix if prefix is not None else start, card_end, "CARD"),
            )

    def __call__(self, text):
        previous = self.reference(text)
        if not _DIGITS.search(text):
            return previous
        result = list(previous)
        for first, last in _untokenized_ranges(text):
            for index, hit in enumerate(result):
                if hit.kind != "CARD" or not first <= hit.start < hit.end <= last:
                    continue
                start, end = numeric_core(text, hit.start, hit.end)
                left, _ = _scope(text, first, last, start, end)
                candidate = self._prefix(text, left, start, hit.start, end)
                previous_end = result[index - 1].end if index else first
                if previous_end <= candidate < hit.start:
                    result[index] = PiiMatch(candidate, hit.end, hit.kind)
            for start, end, proposal in self._body_replacements(text, first, last):
                overlaps = [
                    (i, hit)
                    for i, hit in enumerate(result)
                    if hit.start < proposal.end and proposal.start < hit.end
                ]
                if not overlaps:
                    result.append(proposal)
                elif len(overlaps) == 1:
                    index, old = overlaps[0]
                    if old.kind == "CARD" and numeric_core(
                        text, old.start, old.end
                    ) == (start, end):
                        result[index] = PiiMatch(
                            min(old.start, proposal.start), proposal.end, old.kind
                        )
            result.sort(key=lambda hit: hit.start)
        return result
