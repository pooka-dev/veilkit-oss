"""Opt-in address start candidates for the synthetic 021 comparison."""

import re

from veilkit import PiiMatch
from veilkit._detection import _untokenized_ranges

from ..generalization.candidates import select_rules
from ..generalization.improved_rules import _ADDRESS, improved_matches

_GAP = r"[ \t]+"
_TOP_FULL = (
    r"서울(?:특별시|시)|(?:부산|대구|인천|광주|대전|울산)(?:광역시|시)|"
    r"세종(?:특별자치시|시)|경기도|강원(?:특별자치도|도)|제주(?:특별자치도|도)|"
    r"(?:충청|경상|전라)[남북]도|전북특별자치도"
)
_TOP_ALIAS = (
    r"서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|제주|"
    r"충남|충북|경남|경북|전남|전북"
)
_LOCAL_NAME = r"[가-힣][가-힣0-9]{0,11}"
# A district suffix alone cannot distinguish an administrative name from prose.
_PREFIX = re.compile(
    rf"(?<![\w@])(?:{_TOP_FULL}|{_TOP_ALIAS}){_GAP}(?:{_LOCAL_NAME}[시군]{_GAP})?"
    rf"(?:{_LOCAL_NAME}구{_GAP})?(?:{_LOCAL_NAME}(?:[읍면동]|[0-9]{{1,3}}가){_GAP})?"
    rf"(?:{_LOCAL_NAME}리{_GAP})?\Z"
)
_MAX_PREFIX = 96


def administrative_start(text, anchor, left_limit=0):
    """Find an ordered horizontal prefix anchored by a named province."""
    prefix = _PREFIX.search(text, max(left_limit, anchor - _MAX_PREFIX), anchor)
    return prefix.start() if prefix else anchor


def corrected_rules(text, protected):
    proposals = improved_matches(text, address_prefix_start=administrative_start)
    return sorted(
        [*protected, *select_rules(proposals, protected)], key=lambda m: m.start
    )


def expand_model_starts(text, matches, protected):
    # Scan intact source units so a numeric anchor cannot end in a token or
    # be created by truncating the original suffix at the model's end offset.
    anchors = {
        offset + anchor.end(): offset + anchor.start()
        for offset, stop in _untokenized_ranges(text)
        for anchor in _ADDRESS.finditer(text[offset:stop])
    }
    protected_spans = set(protected)
    units = iter(_untokenized_ranges(text))
    unit = next(units, None)
    output = []
    for match in matches:
        while unit and unit[1] <= match.start:
            unit = next(units, None)
        anchor = anchors.get(match.end)
        start = match.start
        if (
            match.kind == "ADDRESS"
            and match not in protected_spans
            and anchor is not None
            and unit is not None
            and unit[0] <= start < match.end <= unit[1]
        ):
            limit = max(unit[0], output[-1].end if output else 0)
            # The model may start inside an administrative token or the anchor.
            if anchor >= limit:
                proposed = administrative_start(text, anchor, limit)
                if proposed < anchor:
                    start = min(start, proposed)
        output.append(PiiMatch(start, match.end, match.kind))
    return output
