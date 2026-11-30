"""Experimental public-body context for the independent calibration round."""

import bisect
import re

from veilkit._ko_prose import _ADMIN

from .candidates import Candidate
from .improved_rules import _PARTICLE

PROFILE = "r4-public-body"

_LOCAL_OFFICE = (
    r"(?:[가-힣]{1,12}(?:시청|군청|구청|교육청|교육지원청|보건소|세무서|경찰서|소방서|세관|행정복지센터)"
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
_ADMIN_REGION = (
    rf"(?={_ADMIN}{_PARTICLE}(?![\w@]))[가-힣]{{2,9}}(?:광역시|특별자치시|특별시|특별자치도)"
)
_BRANCH = (
    r"(?:[ \t]+(?:[가-힣]{2,14}(?:지사|지청|지원|본부|지원단)"
    r"|(?:지원|관리|운영|행정|건설|안전|주택|연구|건축)과)"
    r"(?=(?:에서|에는|에도|에게|으로|에|로|의)(?![\w@])))?"
)
_BODY = re.compile(
    rf"(?<![\w@])(?:(?P<anchor>(?:(?P<locality>{_ADMIN})[ \t]+)?"
    rf"(?P<office>{_LOCAL_OFFICE})|{_NATIONAL_BODY}){_BRANCH}|(?P<region>{_ADMIN_REGION}))"
    rf"(?={_PARTICLE}(?![\w@]))"
)


def public_ranges(text, candidates):
    names = {(m.start, m.end) for m in candidates if m.kind == "NAME"}
    for match in _BODY.finditer(text):
        group = "office" if match["office"] else "anchor"
        if match["region"]:
            group = "region"
        core_start, core_end = match.span(group)
        outer_start, outer_end = match.span()
        local_start, local_end = match.span("locality")
        if local_start >= 0 and (local_start, local_end - 1) in names:
            # A detected person followed by 시 or 도 takes precedence over the place.
            outer_start = core_start
        yield outer_start, core_start, core_end, outer_end


def _in_public_body(match, ranges, starts):
    index = bisect.bisect_right(starts, match.start) - 1
    if index < 0:
        return False
    _, core_start, core_end, outer_end = ranges[index]
    if match.kind == "NAME":
        return (
            core_end - core_start >= 5 and core_start <= match.start < match.end <= core_end
        )
    if match.kind == "ORG":
        # Neighbor-only proposals can be a separate organization.
        return (
            match.end <= outer_end and match.start < core_end and core_start < match.end
        )
    return False


class Round4Candidate:
    """Provide proposals to review_plan, which adds the common-policy builtins."""

    def __init__(self, bundle):
        self.parent = Candidate("B-public", bundle, fp_reduction="r3-full")
        self.off = self.parent.off

    def __call__(self, text):
        candidates = self.parent(text)
        ranges = list(public_ranges(text, candidates))
        if not ranges:
            return candidates
        starts = [start for start, *_ in ranges]
        return [match for match in candidates if not _in_public_body(match, ranges, starts)]
