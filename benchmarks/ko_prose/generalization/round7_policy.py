"""Experimental 011 filtering for public administrative entities and codes."""

import re

from veilkit._ko_prose import _ADMIN

from .improved_rules import _PARTICLE
from .round4_policy import _LOCAL_OFFICE
from .round5_policy import _BRANCH
from .round6_policy import Round6Candidate, _Ranges

PROFILE = "r7-public-administration"
_START = r"(?<![\w@])"
_END = rf"(?={_PARTICLE}(?![\w@]))"
_DISTRICT = r"[가-힣]{2,8}(?:시|군|구)"
_CORPORATION = r"(?:국민건강보험공단|국민연금공단|근로복지공단|한국토지주택공사)"
_CODE = re.compile(
    rf"{_START}문서[ \t]*번호[ \t]*[:：]?[ \t]*(?P<document>[가-힣]{{2,12}}과-[0-9]{{4,8}})"
    r"(?=[ \t]*(?:[\r\n(]|$))"
    r"|(?m:^[ \t]*(?:[0-9]+\.[ \t]*)?관련[ \t]*[:：][^\r\n:：]{0,60}?[ \t])"
    r"(?P<related>[가-힣]{2,12}과-[0-9]{4,8})(?=[ \t]*(?:[\r\n(]|$))"
)
_RULES = (
    (
        "administrative-unit",
        re.compile(
            rf"{_START}(?:{_ADMIN}[ \t]+(?:재난안전건설본부|공동체지원국|자연재난과)"
            rf"|{_CORPORATION}[ \t]+(?:수급권관리부|주거복지기획처|[가-힣]{{2,7}}지역본부)){_END}"
        ),
        frozenset({"ORG"}),
    ),
    (
        "local-government",
        re.compile(
            rf"{_START}(?:{_ADMIN}[ \t]*농업기술원|{_DISTRICT}[ \t]+농업기술센터"
            rf"|{_ADMIN}[ \t]+지적재조사위원회|{_DISTRICT}의회[ \t]+[가-힣]{{2,12}}위원회){_END}"
        ),
        frozenset({"ORG"}),
    ),
    (
        "local-office-address",
        re.compile(
            rf"{_START}{_DISTRICT}[ \t]+[가-힣]{{2,8}}(?:동|읍|면)[ \t]+행정복지센터{_END}"
        ),
        frozenset({"ADDRESS", "ORG"}),
    ),
    (
        "local-office-org",
        re.compile(rf"{_START}{_DISTRICT}[ \t]+{_LOCAL_OFFICE}{_END}"),
        frozenset({"ORG"}),
    ),
    (
        "corporation-branch",
        re.compile(rf"{_START}{_CORPORATION}(?P<branch>{_BRANCH.pattern})"),
        frozenset({"ORG"}),
    ),
    (
        "agency-name",
        re.compile(
            rf"{_START}(?:한국소비자원|서울연구원|KOTRA|서울특별시120다산콜재단|{_ADMIN}교육감){_END}"
        ),
        frozenset({"ORG"}),
    ),
    ("department-reference", _CODE, frozenset({"ADDRESS", "ORG"})),
)
RULES = tuple(rule for rule, _, _ in _RULES)


def decisions(text, proposals, enabled=RULES):
    active_ranges = tuple(
        (
            name,
            _Ranges(m.span(m.lastgroup or 0) for m in pattern.finditer(text)),
            kinds,
        )
        for name, pattern, kinds in _RULES
        if name in enabled
    )
    for proposal in proposals:
        reason = next(
            (
                name
                for name, ranges, kinds in active_ranges
                if proposal.kind in kinds and ranges.contains(proposal)
            ),
            None,
        )
        yield proposal, reason


class Round7Candidate(Round6Candidate):
    def __call__(self, text):
        return [
            proposal
            for proposal, reason in decisions(text, super().__call__(text))
            if reason is None
        ]
