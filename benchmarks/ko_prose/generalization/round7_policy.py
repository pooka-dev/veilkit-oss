"""Experimental 011 filtering for exact public names and document serials."""

import re

from veilkit._ko_prose import _ADMIN

from .improved_rules import _PARTICLE
from .round6_policy import Round6Candidate, _Ranges
from .round7_public_names import (
    CENTRAL_BODIES,
    JUDICIAL_AND_CONSTITUTIONAL_BODIES,
    MUNICIPAL_NAMES,
    MUNICIPAL_OFFICES,
    SOCIAL_INSURANCE_BODIES,
)

PROFILE = "r7-public-administration"
_EDUCATION = re.compile(rf"(?<![\w@]){_ADMIN}[ \t]*교육감(?={_PARTICLE}(?![\w@]))")
_CODE = re.compile(
    r"^[ \t]*(?:문서[ \t]*번호|생산등록번호)[ \t]*[:：]?[ \t]*"
    r"[가-힣]{2,12}과-(?P<serial>[0-9]{1,8})(?=[ \t]*(?:\r?$|\())",
    re.MULTILINE,
)
_ORG = frozenset({"ORG"})
_COMPANY = r"(?:주식회사|유한책임회사|유한회사|합명회사|합자회사|\(주\)|㈜)"
_PRIVATE_PREFIX = re.compile(
    rf"(?:{_COMPANY}|(?:회사명|법인명|업체명)[ \t]*[:：])[ \t]*$"
)
_PRIVATE_SUFFIX = re.compile(rf"[ \t]*{_COMPANY}(?![\w@])")


def _named_body(names, *, trailing=r""):
    alternatives = "|".join(
        re.escape(name) for name in sorted(names, key=lambda n: (-len(n), n))
    )
    return re.compile(rf"(?<![\w@])(?:{alternatives}){trailing}(?![\w@])")


_PUBLIC_NAME_RULES = (
    ("central-body", _named_body(CENTRAL_BODIES), _ORG),
    ("constitutional-judicial", _named_body(JUDICIAL_AND_CONSTITUTIONAL_BODIES), _ORG),
    ("social-insurance", _named_body(SOCIAL_INSURANCE_BODIES), _ORG),
    ("municipal-office", _named_body(MUNICIPAL_OFFICES), _ORG),
    (
        "municipal-farm-service",
        _named_body(
            {name for name in MUNICIPAL_NAMES if name.endswith(("시", "군"))},
            trailing=r"[ \t]+농업기술센터",
        ),
        _ORG,
    ),
)
_PUBLIC_NAME_RULE_IDS = frozenset(name for name, _, _ in _PUBLIC_NAME_RULES)
_RULES = (
    ("education-authority", _EDUCATION, frozenset({"ORG"})),
    ("document-serial", _CODE, frozenset({"ADDRESS"})),
    *_PUBLIC_NAME_RULES,
)
RULES = tuple(rule for rule, _, _ in _RULES)


def _matching_ranges(text, name, pattern):
    for match in pattern.finditer(text):
        start, end = match.span(match.lastgroup or 0)
        if name not in _PUBLIC_NAME_RULE_IDS or (
            not _PRIVATE_PREFIX.search(text, max(0, start - 32), start)
            and not _PRIVATE_SUFFIX.match(text, end)
        ):
            yield start, end


def decisions(text, proposals, enabled=RULES):
    kinds_present = {proposal.kind for proposal in proposals}
    active_ranges = tuple(
        (
            name,
            _Ranges(_matching_ranges(text, name, pattern)),
            kinds,
        )
        for name, pattern, kinds in _RULES
        if name in enabled and kinds_present & kinds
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
