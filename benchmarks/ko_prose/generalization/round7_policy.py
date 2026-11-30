"""Experimental 011 filtering for education authorities and document serials."""

import re

from veilkit._ko_prose import _ADMIN

from .improved_rules import _PARTICLE
from .round6_policy import Round6Candidate, _Ranges

PROFILE = "r7-public-administration"
_EDUCATION = re.compile(rf"(?<![\w@]){_ADMIN}[ \t]*교육감(?={_PARTICLE}(?![\w@]))")
_CODE = re.compile(
    r"^[ \t]*(?:문서[ \t]*번호|생산등록번호)[ \t]*[:：]?[ \t]*"
    r"[가-힣]{2,12}과-(?P<serial>[0-9]{1,8})(?=[ \t]*(?:\r?$|\())",
    re.MULTILINE,
)
_RULES = (
    ("education-authority", _EDUCATION, frozenset({"ORG"})),
    ("document-serial", _CODE, frozenset({"ADDRESS"})),
)
RULES = tuple(rule for rule, _, _ in _RULES)


def decisions(text, proposals, enabled=RULES):
    kinds_present = {proposal.kind for proposal in proposals}
    active_ranges = tuple(
        (
            name,
            _Ranges(m.span(m.lastgroup or 0) for m in pattern.finditer(text)),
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
