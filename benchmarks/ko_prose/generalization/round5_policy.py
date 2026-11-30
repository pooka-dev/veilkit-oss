"""Opt-in 011 proposal filtering for public places, context, and codes."""

import re

from veilkit import PiiMatch
from veilkit._ko_prose import _ADMIN

from .improved_rules import _PARTICLE
from .round4_policy import Round4Candidate, public_ranges

PROFILE = "r5-public-context"

_START = r"(?<![\w@])"
_END = rf"(?={_PARTICLE}(?![\w@]))"
_PLACE_CASE = (
    r"(?=(?:에서도|에서는|에서|에는|에도|까지|부터|으로|에|로)(?![\w@])"
    r"|[ \t]+(?:인근|일대|부근|방면|앞|주변)(?!\w))"
)
_CITY = r"(?:서울|부산|대구|인천|광주|대전|울산|세종|제주)"
_VENUE = (
    r"[가-힣0-9]{2,14}(?:공항|터미널|공원|광장|박물관|전시장|체육관|도서관|교차로|사거리|해수욕장|역)"
)
_PLACE = re.compile(
    rf"{_START}(?:{_VENUE}|{_ADMIN}|{_CITY}(?:[ \t]+[가-힣]{{2,9}}(?:구|군|동))?){_PLACE_CASE}"
)
_REGION_OFFICE = re.compile(
    rf"{_START}(?:{_ADMIN}|[가-힣]{{2,8}}(?:시|군|구|읍|면|동))"
    r"(?=[ \t]+(?:행정과|문화관광과|재난안전|공동체지원|자연재난|안전총괄))"
)
_SCHOOL = re.compile(
    rf"{_START}(?:(?:국립|공립|시립|도립|군립)[ \t]*[가-힣]{{2,9}}(?:초등학교|중학교|고등학교)"
    rf"|(?:서울|부산|인천|제주|경북|전북|충남|충북|전남|경상국립|강원)대학교(?:병원)?){_END}"
)
_UNIT = (
    r"(?:세무|기획예산|교통행정|생활안전|교통안전|학교안전|예방안전|학생안전|"
    r"재난안전건설|재난안전관리|공동체지원|자연재난|공원녹지|문화관광|안전건설|"
    r"행정복지|시설지원|환경위생|건축|안전총괄)(?:실|국|과|팀|계|본부|부)"
)
_BRANCH = re.compile(rf"[ \t]+(?:[가-힣]{{2,7}}(?:지역본부|지청|지사|지원)|{_UNIT}){_END}")
_DEPARTMENT = re.compile(rf"{_START}{_UNIT}{_END}")
_CONTEXT = re.compile(
    r"(?m)^[ \t]*(?:Subject|From|To|Cc|Courier|Location|Date|Vendor)(?=[ \t]*:)"
    r"|^[ \t]*Hi(?=[ \t]+[A-Z])"
    r"|(?<=\|)[ \t]*(?:Keynote|Panel[ \t]+[A-Z]|건강보험|노동|지방세)(?=[ \t]*\|)"
    r"|(?<!\w)Keynote(?=[ \t]+speaker(?!\w))"
    r"|(?<=\()(?:가나다순|발췌|안)(?=\))"
    r"|(?<!\w)위[ \t]+호(?=와[ \t]+관련)"
    r"|(?<!\w)재상담(?=[ \t]+시(?!\w))"
    r"|(?<!\w)공석(?=[ \t]*\(\[PERSON_[0-9]+\])"
)
_CODE = re.compile(
    r"(?<![\w@])(?:공고|고시|공문|안건|회람)[ \t]*(?P<notice>제[ \t]*[0-9]+(?:-[0-9]+)?호)(?![\w@-])"
    r"|(?<![\w@])(?:문서[ \t]*번호|접수[ \t]*번호|사건[ \t]*번호|품목[ \t]*코드|"
    r"관리[ \t]*번호|기록[ \t]*번호|안건[ \t]*번호)"
    r"[ \t]*[:：#]?[ \t]*(?P<ref>[A-Z0-9가-힣]{2,}(?:-[A-Z0-9가-힣]{2,})+)(?![\w@-])"
    r"|(?<=「)[가-힣0-9 \t]{2,30}(?:법|법률|기준|조례|규칙|시행령|시행규칙)(?=」)"
)
_PERSON_FIELD = re.compile(r"(?:이름|성명|작성자|신청인|담당자|참석자)[ \t]*[:：=][ \t]*$")
_HONORIFIC = re.compile(r"(?:Mr|Mrs|Ms|Dr|Prof)\.[ \t]+(?=[A-Z])")
_GREETING = re.compile(r"Hi[ \t]+(?=[A-Z])")
_FIELD_TAIL = re.compile(r"\r?\n(?:Cc|To|From|Subject)$")


def _inside(match, ranges):
    return any(start <= match.start < match.end <= end for start, end in ranges)


def _negative_ranges(text, candidates):
    places = [m.span() for m in _PLACE.finditer(text)]
    places.extend(m.span() for m in _SCHOOL.finditer(text))
    districts = [m.span() for m in _REGION_OFFICE.finditer(text)]
    contexts = [m.span() for m in _CONTEXT.finditer(text)]
    contexts.extend(m.span() for m in _DEPARTMENT.finditer(text))
    codes = [m.span(m.lastgroup or 0) for m in _CODE.finditer(text)]
    branches = []
    for _, start, end, _ in public_ranges(text, candidates):
        branch = _BRANCH.match(text, end)
        if branch is not None:
            branches.append((start, end, branch.end()))
    return places, districts, contexts, codes, branches


def _trim_name(text, match):
    start, end = match.start, match.end
    title = _HONORIFIC.match(text, start, end)
    if title is None and (start == 0 or text[start - 1] in "\r\n"):
        title = _GREETING.match(text, start, end)
    if title is not None:
        start = title.end()
    field = _FIELD_TAIL.search(text, start, end)
    if field is not None and text[end : end + 1] == ":":
        end = field.start()
    return PiiMatch(start, end, "NAME") if start < end else match


def proposals(text, candidates):
    places, districts, contexts, codes, branches = _negative_ranges(text, candidates)
    for match in candidates:
        if match.kind not in {"NAME", "ORG", "ADDRESS"}:
            yield match
            continue
        if match.kind == "NAME" and _PERSON_FIELD.search(
            text, max(0, match.start - 24), match.start
        ):
            yield match
            continue
        if _inside(match, codes):
            continue
        if match.kind != "ADDRESS":
            if _inside(match, places) or _inside(match, contexts):
                continue
            if (
                match.kind == "ORG"
                and (
                    _inside(match, districts)
                    or any(
                        start <= match.start < end < match.end <= stop
                        for start, end, stop in branches
                    )
                )
            ):
                continue
        yield _trim_name(text, match) if match.kind == "NAME" else match


class Round5Candidate:
    """Generate proposals for the frozen 011 review entry point."""

    def __init__(self, bundle):
        self.parent = Round4Candidate(bundle)
        self.off = self.parent.off

    def __call__(self, text):
        return list(proposals(text, self.parent(text)))
