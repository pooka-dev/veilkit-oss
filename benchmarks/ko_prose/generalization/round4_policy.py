"""Experimental public-body context for the independent calibration round."""

import bisect
import re

from veilkit import detect

from .candidates import Candidate
from .improved_rules import _PARTICLE

PROFILE = "r4-public-body"

_LOCALITY = r"(?:[가-힣]{1,8}(?:특별자치시|특별자치도|특별시|광역시|시|도)[ \t]+)?"
_LOCAL_OFFICE = (
    rf"{_LOCALITY}(?:[가-힣]{{1,12}}(?:시청|군청|구청|교육청|교육지원청|보건소|세무서|경찰서|소방서|세관|행정복지센터)"
    r"|(?:행정복지센터|보건소|세관))"
)
_NATIONAL_BODY = (
    r"(?:국립[가-힣]{1,17}(?:대학교|병원|센터|연구원|관리원|박물관|도서관)"
    r"|(?:국가|중앙)[가-힣]{1,16}(?:청|위원회|관리원)"
    r"|(?:국민|한국)[가-힣]{2,16}(?:공단|공사|진흥원|평가원|관리원|소비자원)"
    r"|[가-힣]{0,12}(?:지방법원|고등법원|지방고용노동청)"
    r"|(?:기상|통계|조달|질병관리|국세|검찰|경찰|소방|관세|병무|산림|특허|문화유산|국가유산)청"
    r"|(?:행정안전|보건복지|고용노동|중소벤처기업|기획재정|문화체육관광|환경|국토교통|교육|법무|외교|통일|국방|산업통상자원|농림축산식품|해양수산)부"
    r"|(?:개인정보보호|공정거래|금융|방송통신|국민권익|원자력안전)위원회)"
)
_ADMIN_REGION = r"[가-힣]{2,9}(?:광역시|특별자치시|특별시|특별자치도)"
_BRANCH = r"(?:[ \t]+[가-힣]{2,14}(?:지사|지청|지원|본부|지원단|지원과|관리과|운영과|행정과|건설과|안전과|주택과|연구과|건축과|과|실))?"
_BODY = re.compile(
    rf"(?<![\w@])(?P<anchor>{_LOCAL_OFFICE}|{_NATIONAL_BODY}|{_ADMIN_REGION})(?P<branch>{_BRANCH})"
    rf"(?={_PARTICLE}(?![\w@]))"
)


def public_ranges(text):
    core, outer = [], []
    for match in _BODY.finditer(text):
        core.append(match.span("anchor"))
        outer.append(match.span())
    return core, outer


def _within(match, ranges, starts):
    index = bisect.bisect_right(starts, match.start) - 1
    return index >= 0 and match.end <= ranges[index][1]


class Round4Candidate:
    def __init__(self, bundle):
        self.parent = Candidate("B-public", bundle, fp_reduction="r3-full")
        self.off = self.parent.off

    def __call__(self, text):
        candidates = self.parent(text)
        core, outer = public_ranges(text)
        if not core:
            return candidates
        protected = set(detect(text, policy=self.off))
        name_ranges = [(start, end) for start, end in core if end - start >= 5]
        name_starts = [start for start, _ in name_ranges]
        outer_starts = [start for start, _ in outer]
        return [
            match
            for match in candidates
            if match in protected
            or not (
                match.kind == "NAME"
                and _within(match, name_ranges, name_starts)
                or match.kind == "ORG"
                and _within(match, outer, outer_starts)
            )
        ]
