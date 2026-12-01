"""Benchmark-only candidates for the Korean financial span experiment."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from veilkit import PiiMatch
from veilkit import _financial_recall as rules
from veilkit._detection import _untokenized_ranges
from veilkit._lexicons import _terms

from benchmarks.kdpii.candidate_recall import _DIGITS, _RUN
from benchmarks.kdpii.evaluate import dialogue_split, numeric_core
from benchmarks.kdpii.finance_classification import experimental, frozen, institutions

_LABELS = {"QT_ACCOUNT_NUMBER": "ACCOUNT", "QT_CARD_NUMBER": "CARD"}
_FINANCE = frozenset(_LABELS.values())
_SCOPE = re.compile(r"[\r\n;；|!?！？]|\.(?=[ \t])")
_CARD = re.compile(r"(?:신용|체크)?[ \t]*카드[ \t]*(?:번호|결제)?")
_REJECT_CARD = re.compile(
    r"카드[ \t]*번호(?:는|가|은|이)?[ \t]*(?:아니|아님|아닌|무관)"
)
_UNRELATED_FIELD = re.compile(
    r"(?:주문|송장|운송장|배송|상품|예약|시리얼|고객|사번|단말기)[ \t]*(?:번호|코드|ID)?[ \t]*[:：=][ \t]*$",
    re.IGNORECASE,
)
_MALFORMED_EXPIRY = re.compile(
    r"[ \t]+(?:0[1-9]|1[0-2])/(?:[0-9]{4}|[0-9]{2})(?:\d|[A-Za-z_:/‐‑‒–—―−-])"
)
_UNIT = re.compile(r"[ \t]*(?:[원건개명년월일]|%)(?=$|[^가-힣A-Za-z])")
_SUFFIX_GRAMMAR = re.compile(
    r"(?=$|[^가-힣A-Za-z]|(?:이고요|이구요|이었어요|인데요|이네요|이야|이에요|이어서|"
    r"입니다만|입니다|예요|이라서|이라구요|이라고|이라고요|인거죠|으로|로|은|는|에|이|가|"
    r"하고|랑|와|과|인데|부터|까지|맞죠|맞아요|이죠|요|야)(?=$|[^가-힣A-Za-z]))"
)
_TOKEN_WORD = re.compile(r"[가-힣A-Za-z]{2,20}(?:[ \t]+[가-힣A-Za-z]{2,20}){0,2}\Z")
_LEFT_SERIAL = re.compile(r"[0-9０-９][ \t]*[:：/‐‑‒–—―−][ \t]*$")
_RIGHT_SERIAL = re.compile(r"[ \t]*[:：/‐‑‒–—―−][ \t]*\d")


@dataclass(frozen=True)
class Version:
    focus: str
    min_support: int = 0
    bank_grammar: bool = False
    issuer_grammar: bool = False
    learned_aliases: int = 0
    split_runs: bool = False
    scoped_labels: bool = False
    trust_shape_conflicts: bool = False
    context_gate: bool = False


VERSIONS = (
    Version("유효기간 뒤 숫자·기호 경계"),
    Version("반복 지원이 큰 숫자 묶음 형태", 10),
    Version("소수 형태까지 확장", 3),
    Version("등록 은행명 뒤 구어체 경계", 3, bank_grammar=True),
    Version("등록 카드사·결제망 조합", 3, bank_grammar=True, issuer_grammar=True),
    Version("두 대화 이상에서 확인된 기관 별칭", 3, True, True, 2),
    Version("세 대화 이상으로 별칭 근거 강화", 3, True, True, 3),
    Version("거래 라벨과 숫자 형태 충돌 해결", 3, True, True, 2, scoped_labels=True),
    Version("긴 숫자열의 부분 구간 선택", 3, True, True, 2, True, True),
    Version("숫자 본체가 같은 금융 유형 재판정", 3, True, True, 2, True, True, True),
    Version(
        "낮은 빈도 유형은 명시 단서와 결합", 1, True, True, 2, True, True, True, True
    ),
    Version("빈도 1 형태도 일반 후보에 포함", 1, True, True, 2, True, True, True),
    Version("공개 목록 기관만 사용", 1, True, True, 0, True, True, True),
    Version(
        "금융 문맥으로 형태 약한 후보 제한", 3, True, True, 2, True, True, True, True
    ),
    Version("등록 은행명 확장만 적용", 0, True),
    Version("카드사 경계와 별칭만 보강", 0, False, True, 2),
    Version("전체 숫자열만 판정", 1, True, True, 2, False, True, True),
    Version(
        "반복 별칭 없이 고정 기관·형태 결합", 3, True, True, 0, True, True, True, True
    ),
    Version("재판정 없이 금융 값 누락만 보완", 1, True, True, 2, True, True, False),
    Version("고빈도 형태와 낮은 문맥 임계점 비교", 6, True, True, 2, True, True, True),
)
assert len(VERSIONS) == 20


def _shape(subject):
    return tuple(len(item[0]) for item in _DIGITS.finditer(subject))


def learn(dialogues):
    """Build in-memory shape evidence and tally nonnumeric institution cues from dev."""
    shapes = defaultdict(Counter)
    aliases = defaultdict(Counter)
    for dialogue in dialogues:
        sentences = dialogue["sentence"]
        if dialogue_split(sentences[0]["id"].rpartition(".")[0]) != "dev":
            continue
        seen_aliases = set()
        for row in sentences:
            text = row["form"]
            gold = {}
            for annotation in row["PNE"]:
                start, end = annotation["begin"], annotation["end"]
                if (
                    not 0 <= start < end <= len(text)
                    or text[start:end] != annotation["form"]
                ):
                    continue
                core = numeric_core(text, start, end)
                kind = _LABELS.get(annotation["label"], "OTHER")
                gold[core] = kind
                if kind in _FINANCE:
                    for side, affix in (
                        ("before", text[start : core[0]]),
                        ("after", text[core[1] : end]),
                    ):
                        term = affix.strip(" \t-").casefold()
                        if _TOKEN_WORD.fullmatch(term):
                            seen_aliases.add((kind, side, term))
            for run in _RUN.finditer(text):
                group = _shape(run[0])
                if 10 <= sum(group) <= 19:
                    shapes[group][gold.get(run.span(), "OTHER")] += 1
        for kind, side, term in seen_aliases:
            aliases[kind, side][term] += 1
    return dict(shapes), dict(aliases)


def _alternatives(terms):
    terms = {term for term in terms if term}
    return "|".join(
        r"[ \t]*".join(map(re.escape, term.split()))
        for term in sorted(terms, key=lambda name: (-len(name), name))
    )


def _extra_patterns(version, aliases):
    terms = _terms("KR")
    banks = set(terms["bank"]) | set(terms["bank_alias"])
    issuers = set(terms["card_issuer"]) | set(terms["bank_card_issuer"])
    networks = set(terms["card_network"])
    if version.learned_aliases:
        for kind, term_set in (("ACCOUNT", banks), ("CARD", issuers)):
            side = "after" if kind == "ACCOUNT" else "before"
            term_set.update(
                word
                for word, count in aliases.get((kind, side), {}).items()
                if count >= version.learned_aliases
            )
    bank_head, bank_tail, card_head, _ = institutions()
    if version.bank_grammar:
        bank_rx = _alternatives(banks)
        bank_head = re.compile(
            rf"(?<![가-힣A-Za-z])({bank_rx})[ \t-]{{0,2}}$", re.IGNORECASE
        )
        bank_tail = re.compile(
            rf"[ \t-]{{0,2}}({bank_rx})" + _SUFFIX_GRAMMAR.pattern, re.IGNORECASE
        )
    if version.issuer_grammar:
        card_base = _alternatives(issuers | banks)
        network = _alternatives(networks)
        card_rx = rf"(?:{card_base})(?:[ \t]*(?:프리미엄|플래티넘|골드|체크|신용))?[ \t]*(?:(?:{network})[ \t]*)?카드"
        prefix = r"(?<![가-힣A-Za-z])("
        card_head = re.compile(
            prefix
            + card_rx
            + "|"
            + _alternatives(issuers)
            + "|"
            + card_head.pattern.removeprefix(prefix),
            card_head.flags,
        )
    return bank_head, bank_tail, card_head


def _base(text):
    matches = experimental(text)
    if _MALFORMED_EXPIRY.search(text) and any(
        hit.kind == "CARD"
        and _MALFORMED_EXPIRY.match(text, numeric_core(text, hit.start, hit.end)[1])
        for hit in matches
    ):
        return frozen(text)
    return matches


class DetectorV2:
    def __init__(self, version, shapes, aliases):
        self.version = version
        self.shapes = shapes
        self.bank_head, self.bank_tail, self.card_head = _extra_patterns(
            version, aliases
        )

    def _windows(self, text):
        for first, stop in _untokenized_ranges(text):
            for run in _RUN.finditer(text, first, stop):
                if not 10 <= run.end() - run.start() <= 96:
                    continue
                groups = list(_DIGITS.finditer(text, *run.span()))
                widths = tuple(len(group[0]) for group in groups)
                yield run.start(), run.end(), first, stop, widths, False
                if not self.version.split_runs or len(widths) < 2 or len(widths) > 7:
                    continue
                for start in range(len(widths)):
                    for end in range(start + 1, len(widths) + 1):
                        if (start, end) != (0, len(widths)) and 10 <= sum(
                            widths[start:end]
                        ) <= 19:
                            yield (
                                groups[start].start(),
                                groups[end - 1].end(),
                                first,
                                stop,
                                widths[start:end],
                                True,
                            )

    def _proposal(self, text, start, end, origin, limit, widths, partial):
        if not 10 <= sum(widths) <= 19 or "." in text[start:end]:
            return None
        left, right = max(origin, start - 48), min(limit, end + 30)
        for boundary in _SCOPE.finditer(text, left, start):
            left = boundary.end()
        if (boundary := _SCOPE.search(text, end, right)) is not None:
            right = boundary.start()
        prior_char = text[max(0, start - 1) : start]
        next_char = text[end : end + 1]
        if (
            prior_char in ("/", "_", ".")
            or prior_char.isdigit()
            or next_char.isdigit()
            or _LEFT_SERIAL.search(text, left, start)
            or _RIGHT_SERIAL.match(text, end, right)
            or _MALFORMED_EXPIRY.match(text, end, right)
        ):
            return None
        a = self.bank_head.search(text, left, start)
        b = self.bank_tail.match(text, end, right)
        card = self.card_head.search(text, left, start)
        if b and (a or rules._NUMBER_AFTER.match(text, b.end(1), right)):
            b = None
        account_label = rules._ACCOUNT_FIELD.search(text, left, start)
        card_label = rules._CARD_LABEL.search(text, left, start)
        if card and not account_label:
            account_label = rules._ACCOUNT_FIELD.search(text, left, card.start(1))
        if partial and not (account_label or card_label or card or a or b):
            return None
        if (
            (prior_char.isascii() and prior_char.isalpha() and not (a or card))
            or (
                next_char.isascii()
                and (next_char.isalpha() or next_char in "/_")
                and next_char
            )
            or _UNRELATED_FIELD.search(text, left, start)
            or _REJECT_CARD.search(text, left, start)
        ):
            return None

        context = rules._ACCOUNT_CONTEXT.search(text, left, start)
        card_context = _CARD.search(text, left, start)
        unrelated = rules._UNRELATED.search(
            text, left, start
        ) or rules._UNRELATED.search(text, end, right)
        supports = self.shapes.get(widths, {})
        known = [
            kind
            for kind in _FINANCE
            if self.version.min_support
            and supports.get(kind, 0) >= self.version.min_support
            and not supports.get("OTHER", 0)
            and not any(supports.get(other, 0) for other in _FINANCE - {kind})
        ]
        evidence = bool(
            account_label or card_label or a or b or card or context or card_context
        )
        if not (known or evidence):
            return None
        if (
            unrelated
            and not (account_label or card_label)
            and not (
                self.version.scoped_labels and (a or b) and context and not card_context
            )
        ):
            return None
        if _UNIT.match(text, end, right) and not (
            account_label or card_label or a or b or card
        ):
            return None

        if account_label and sum(widths) <= 14:
            kind = "ACCOUNT"
        elif card_label and sum(widths) >= 14:
            kind = "CARD"
        elif known and (evidence or not self.version.context_gate):
            kind = known[0]
        elif (
            card
            and sum(widths) >= 14
            and (self.version.issuer_grammar or widths in rules._CARD_GROUPS)
        ):
            kind = "CARD"
        elif (a or b) and sum(widths) <= 14 and self.version.bank_grammar:
            kind = "ACCOUNT"
        else:
            return None

        if kind == "ACCOUNT":
            start = a.start(1) if a else start
            end = b.end(1) if b else end
        elif card:
            start = card.start(1)
        return (
            PiiMatch(start, end, kind),
            bool(account_label or card_label),
            bool(known),
        )

    def __call__(self, text):
        baseline = _base(text)
        if not (
            self.version.min_support
            or self.version.bank_grammar
            or self.version.issuer_grammar
        ):
            return baseline
        fixed = [match for match in baseline if match.kind not in _FINANCE]
        financial = [match for match in baseline if match.kind in _FINANCE]
        direct = []
        partials = []
        for start, end, left, right, widths, partial in self._windows(text):
            candidate = self._proposal(text, start, end, left, right, widths, partial)
            if candidate:
                (partials if partial else direct).append((candidate, (start, end)))
        for (proposal, explicit, known), body in direct + partials:
            if any(
                item.start < proposal.end and proposal.start < item.end
                for item in fixed
            ):
                continue
            overlaps = [
                m
                for m in financial
                if m.start < proposal.end and proposal.start < m.end
            ]
            if len(overlaps) > 1:
                continue
            if overlaps:
                old = overlaps[0]
                if numeric_core(text, old.start, old.end) != body:
                    continue
                if old.kind != proposal.kind and not (
                    explicit or (known and self.version.trust_shape_conflicts)
                ):
                    continue
                if old.kind == proposal.kind and (
                    old.start <= proposal.start and old.end >= proposal.end
                ):
                    continue
                financial.remove(old)
            financial.append(proposal)
        return sorted(fixed + financial, key=lambda match: match.start)
