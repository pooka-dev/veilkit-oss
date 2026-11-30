"""Opt-in review of public institutions, gazette notices and name boundaries."""

import re
from bisect import bisect_right

from .round4_policy import Round4Candidate, public_ranges
from .round5_policy import (
    _BRANCH,
    _DEPARTMENT,
    _PERSON_FIELD,
    _REGION_OFFICE,
    _SCHOOL,
    _trim_name,
)

PROFILE = "r6-public-institution"
_NOTICE = re.compile(
    r"(?<![\w@])(?:공고|고시)[ \t]*(제[ \t]*[0-9]+(?:-[0-9]+)?호)(?![\w@-])"
)


class _Ranges:
    """Disjoint matches of one regex, in source order."""

    def __init__(self, spans):
        self.spans = list(spans)

    def containing_start(self, start):
        index = bisect_right(self.spans, start, key=lambda span: span[0]) - 1
        return self.spans[index] if index >= 0 else None

    def contains(self, match):
        span = self.containing_start(match.start)
        return span is not None and match.end <= span[1]


def _branches(text, candidates):
    for _, start, end, _ in public_ranges(text, candidates):
        branch = _BRANCH.match(text, end)
        if branch:
            yield start, end, branch.end()


def decisions(text, candidates):
    """Yield the original, surviving proposal (if any), and first applicable rule."""
    schools = _Ranges(m.span() for m in _SCHOOL.finditer(text))
    districts = _Ranges(m.span() for m in _REGION_OFFICE.finditer(text))
    departments = _Ranges(m.span() for m in _DEPARTMENT.finditer(text))
    notices = _Ranges(m.span(1) for m in _NOTICE.finditer(text))
    branches = _Ranges(_branches(text, candidates))
    for match in candidates:
        changed, rule = match, None
        if match.kind == "NAME" and _PERSON_FIELD.search(
            text, max(0, match.start - 24), match.start
        ):
            pass
        elif match.kind in {"ADDRESS", "NAME", "ORG"} and notices.contains(match):
            changed, rule = None, "notice"
        elif match.kind in {"NAME", "ORG"}:
            if schools.contains(match):
                changed, rule = None, "school"
            elif departments.contains(match):
                changed, rule = None, "department"
            elif match.kind == "ORG" and districts.contains(match):
                changed, rule = None, "district"
            elif match.kind == "ORG":
                branch = branches.containing_start(match.start)
                if branch and match.start < branch[1] < match.end <= branch[2]:
                    changed, rule = None, "branch"
            else:
                changed = _trim_name(text, match)
                if changed != match:
                    rule = "trim"
        yield match, changed, rule


class Round6Candidate(Round4Candidate):
    def __call__(self, text):
        candidates = super().__call__(text)
        return [
            after for _, after, _ in decisions(text, candidates) if after is not None
        ]
