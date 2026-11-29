"""Experimental Korean rules and contextual public-value exceptions for task 015."""

import re
from collections.abc import Iterator

from veilkit import PiiMatch
from veilkit._detection import _untokenized_ranges
from veilkit._ko_prose import _GENERIC_ORG, _NONPERSON, _SURNAMES, prose_matches

_EDGE = r"(?<![\w@])"
_PARTICLE = r"(?:에게만|에게는|에게|한테도|한테|께서|께|으로는|으로|에서도|에서는|에서|에도|에는|부터|까지|이라면|이고|이며|이었어요|이었다|이라고|입니다|이다|였다|예요|이라는|라는|라고|이나|이랑|랑|하고|와|과|이|가|은|는|을|를|도|만|에|의|로)?"
_WORD_END = rf"(?={_PARTICLE}(?![\w@]))"
_COMPOUND = "남궁|황보|선우|제갈|독고|동방|사공|서문|망절|소봉|어금|장곡"
_SINGLE = (
    _SURNAMES
    + "가공갈경금기길도두라람명모마방변복빈사설소순시심연옥온용왕좌탁판편표피함현형호화"
)
_PERSON = rf"(?:(?:{_COMPOUND})[ \t]?[가-힣]{{1,2}}|[{_SINGLE}][ \t]?[가-힣]{{1,2}})"
_TITLE = r"(?:선생님|위원장|위원|설계사|과장|대리|계장|팀장|주무관|사무관|박사|교수|연구원|님|씨)"
_ROLE = (
    r"(?:작성자|담당자|검토자|성명|이름|인수인|수령인|수신인|발신인|서명자|승인자|승인[ \t]+서명|"
    r"감독자|발표자|입회인|확인자|책임자|교대자|당사자|소유자|받는[ \t]+분|"
    r"(?:찍은|푼|잰|맡은|서명한|기록한|확인한)[ \t]+(?:사람|이))"
)
_PERSON_ROLE = re.compile(
    rf"{_EDGE}{_ROLE}(?:은|는|이|가|으로는)?(?:[ \t]+|[ \t]*[:：=(][ \t]*)"
    rf"(?P<value>{_PERSON}){_WORD_END}"
)
_PERSON_TITLE = re.compile(
    rf"{_EDGE}(?P<value>{_PERSON})(?:[ \t]+{_TITLE}|님|씨){_WORD_END}"
)
_PERSON_COMPOUND = re.compile(
    rf"{_EDGE}(?P<value>(?:{_COMPOUND})[가-힣]{{2}})(?=(?:이|가|은|는|의|에게|과|와|[ \t]+앞으로)(?!\w))"
)

_ORG_STEM = r"[가-힣A-Za-z][가-힣A-Za-z0-9·&]{1,17}"
_ORG_SUFFIX = (
    r"(?:협동조합|협의회|연구소|연구원|검사원|실험실|작업소|보관소|운영단|기술단|교육청|"
    r"진흥원|대학교|대학병원|위원회|협회|센터|공단|공사|재단|기금|연대|공방|상사|모임|약국|네트워크|데이터랩|테크)"
)
_ORG_FORM = r"(?:\((?:재|사|주)\)|주식회사|유한회사|재단법인|사단법인)"
_ORG_CUE = r"(?:의뢰[ \t]+기관|소속[ \t]+기관|수임기관|주관기관|기관명|법인명|업체명|상호|공급사|위탁자|이관처|협력사)"
_ORG_END = (
    rf"(?=(?:측|명의|담당|분들|{_PARTICLE})(?![\w@])|(?:측|분들){_PARTICLE}(?![\w@]))"
)
_ORG_CONTEXT = re.compile(
    rf"{_EDGE}{_ORG_CUE}(?:은|는|이|가)?(?:[ \t]+|[ \t]*[:：=][ \t]*)"
    rf"(?P<value>(?:{_ORG_FORM}[ \t]*)?(?:{_ORG_STEM}[ \t]+){{0,2}}"
    rf"(?:(?:{_ORG_STEM})?{_ORG_SUFFIX}|{_ORG_STEM}\((?:주|사|재)\))){_ORG_END}"
)
_ORG_NAME = re.compile(
    rf"{_EDGE}(?P<value>(?:{_ORG_FORM}[ \t]+)?"
    rf"(?:(?:{_ORG_STEM}[ \t]+){{1,2}}(?:{_ORG_FORM}[ \t]+)?(?:{_ORG_STEM})?|{_ORG_STEM})"
    rf"{_ORG_SUFFIX}){_ORG_END}"
)
_ORG_CORPORATE = re.compile(
    rf"{_EDGE}(?P<value>{_ORG_FORM}[ \t]+{_ORG_STEM}|{_ORG_STEM}\((?:주|사|재)\)){_ORG_END}"
)
_ORG_UNIT = re.compile(
    rf"{_EDGE}(?P<value>{_ORG_STEM}[ \t]+{_ORG_STEM}실)(?={_PARTICLE}[ \t]+(?:명의|쪽|측|소속)(?!\w))"
)
_ORG_CONNECTIVE = re.compile(
    r"(?:에서|에게|께서|에서의|라는|하고|하신|했다가|었던|했던|하는|적힌|있는|받은|그리고|다음|올해|쪽|측|"
    r"으로|로는|권한의|자료의|[은는이가을를의])$"
)
_SPACES = re.compile(r"[^\s]+[ \t]+")

_PROVINCE = (
    r"(?:서울(?:특별시|시)?|(?:부산|대구|인천|광주|대전|울산)(?:광역시|시)?|세종(?:특별자치시|시)?|"
    r"경기(?:도)?|강원(?:특별자치도|도)?|제주(?:특별자치도|도)?|(?:충청|경상|전라)[남북]도|"
    r"(?:충남|충북|경남|경북|전남|전북)(?:특별자치도)?)"
)
_DISTRICT = r"[가-힣0-9]{1,12}(?:시|군|구|읍|면|동|리|가)"
_DISTRICT_PREFIX = re.compile(
    rf"{_EDGE}(?:{_PROVINCE}[ \t]+(?:{_DISTRICT}[ \t]+){{0,3}}|(?:{_DISTRICT}[ \t]+){{1,3}})\Z"
)
_LOT = r"[가-힣][가-힣0-9]{0,12}(?:동|리|가|면)"
_NUMBER = r"[1-9][0-9]{0,4}(?:-[1-9][0-9]{0,4})?"
_BUILDING = (
    r"(?:[0-9]{1,5}[동관]|[가-힣]{1,12}(?:동|관|마을)(?=[ \t]+(?:지하[ \t]*)?[0-9]))"
)
_UNIT = r"(?:지하[ \t]*)?[0-9]{1,5}(?:층|호)"
_DETAIL = rf"(?:{_BUILDING}|{_UNIT})"
_ADDRESS = re.compile(
    rf"{_EDGE}(?P<street>[가-힣][가-힣0-9·.-]{{0,28}}?(?:대로|길|로)(?:[0-9]{{1,4}}번길)?[ \t]*|"
    rf"(?P<lot>{_LOT})[ \t]*(?:산[ \t]*)?){_NUMBER}(?:번지)?"
    rf"(?:[, \t]+{_DETAIL}){{0,4}}(?:[ \t]+\([가-힣]{{1,12}}동[, \t]+{_UNIT}(?:[ \t]+{_UNIT})?\))?"
    rf"(?={_PARTICLE}(?![\w@]|[.-][0-9]))"
)
_ADDRESS_CUE = re.compile(
    r"(?:주소|위치|수신지|배송지|납품지|현장|방문지)(?:은|는|가|를|이)?[ \t]*[:：=]?[ \t]*$"
)

_CODE_BEFORE = re.compile(
    r"(?:공개[ \t]*(?:품번|코드|식별(?:값|자)|(?:품목|문서)[ \t]*코드)|품번|"
    r"(?:품목|제품|상품|문서|부품|재고)[ \t]*(?:코드|번호))"
    r"(?:은|는|이|가)?[ \t:：=‘“\[\"]*$"
)
_CODE_LOOKUP = re.compile(r"(?:공개|공용)[ \t]*(?:게시판|카탈로그)[ \t]*[:：][ \t]*$")
_CODE_LABEL_AFTER = re.compile(
    r"(?:은|는|이|가)?[ \t’”\]\"]*공개(?:된)?[ \t]+(?:[^\s.,;:]{1,12}[ \t]+){0,2}(?:코드|품번)"
)
_CODE_LOOKUP_AFTER = re.compile(
    r"(?:에|으로|로)?[ \t’”\]\"]*(?:검색|조회)(?:[ \t]*[.,;:!?]|[ \t]*(?:용|한다|하세요))"
)
_CODE_ALIAS = re.compile(
    r"^[ \t]*(?:에|와|과)[ \t]+연결(?:되는|된)[ \t]+(?:기능|메뉴|분류)"
)
_ROOM_ALIAS = re.compile(r"[0-9]{1,5}동[ \t]+[0-9]{1,5}호")
_PUBLIC_ADDRESS_AFTER = re.compile(
    r"(?:은|는|이|가)?[ \t]+공개[ \t]+(?:행사장|행사|경기장|시설)[ \t]+주소"
)
_TITLE_BEFORE = re.compile(
    r"(?:공개[ \t]*)?(?:직함|역할[ \t]+표기|직무[ \t]+표기)(?:은|는|이|가)?[ \t:：=‘“\[\"]*$"
)
_TITLE_AFTER = re.compile(
    r"(?:은|는|이|가|을|를)?[ \t’”\]\"]*(?:직함|직무란|직무[ \t]+표기|사람[ \t]+이름[ \t]+칸에서[ \t]+제외)"
)
_TITLE_WORD = re.compile(
    rf"[가-힣]{{0,9}}(?:위원장|위원|주무관|사무관|담당자|담당|조교|보조|관리관|과장|팀장|강사|판사|검사|책임자|관|원|감|사){_WORD_END}"
)
_TITLE_HONORIFIC = re.compile(
    rf"[가-힣]{{0,6}}(?:조교|조정관|통제관|과장|팀장|강사|책임자)[ \t]*님{_WORD_END}"
)
_COMMON_BEFORE = re.compile(
    r"(?:일반[ \t]+명사|공용어|예시[ \t]+용어)(?:은|는|이|가)?[ \t:：=‘“\[\"]*$"
)
_SENTENCE = re.compile(r"[.!?;\r\n]")


def _names(text):
    for rule in (_PERSON_ROLE, _PERSON_TITLE, _PERSON_COMPOUND):
        for match in rule.finditer(text):
            value = match["value"]
            if value not in _NONPERSON:
                yield PiiMatch(*match.span("value"), "NAME")


def _organizations(text):
    for rule in (_ORG_CONTEXT, _ORG_CORPORATE, _ORG_NAME, _ORG_UNIT):
        for match in rule.finditer(text):
            start, end = match.span("value")
            if rule in (_ORG_NAME, _ORG_UNIT):
                for token in _SPACES.finditer(text, start, end):
                    if _ORG_CONNECTIVE.search(token[0].rstrip()):
                        start = token.end()
            if text[start:end] not in _GENERIC_ORG:
                yield PiiMatch(start, end, "ORG")


def _addresses(text, address_prefix_start=None):
    for match in _ADDRESS.finditer(text):
        start, end = match.span()
        left = text[max(0, start - 64) : start]
        prefix = _DISTRICT_PREFIX.search(left)
        if prefix:
            start -= len(prefix[0])
        if match["lot"] and not (
            prefix
            or "번지" in match[0]
            or "-" in match[0]
            or "산" in match[0]
            or _ADDRESS_CUE.search(left)
        ):
            continue
        if address_prefix_start is not None:
            start = address_prefix_start(text, match.start())
        yield PiiMatch(start, end, "ADDRESS")


def improved_matches(text: str, *, address_prefix_start=None) -> Iterator[PiiMatch]:
    if text.isascii() or not re.search(r"[가-힣]", text):
        return
    for start, end in _untokenized_ranges(text):
        unit = text[start:end]
        # Prefer explicit fields and longer boundaries, with legacy rules as fallback.
        addresses = list(_addresses(unit, address_prefix_start))
        corrected_ends = (
            {match.end for match in addresses}
            if address_prefix_start is not None
            else ()
        )
        proposals = [*_names(unit), *_organizations(unit), *addresses]
        proposals.extend(
            PiiMatch(left, right, kind)
            for left, right, kind in prose_matches(unit, None)
            if kind != "ADDRESS" or right not in corrected_ends
        )
        for match in sorted(
            proposals, key=lambda span: (span.start, -span.end, span.kind)
        ):
            yield PiiMatch(start + match.start, start + match.end, match.kind)


def public_value(text: str, match: PiiMatch) -> bool:
    start, end, kind = match.start, match.end, match.kind
    before = _SENTENCE.split(text[max(0, start - 56) : start])[-1]
    after = text[end : end + 56]
    if _CODE_BEFORE.search(before) or _CODE_LABEL_AFTER.match(after):
        return True
    if kind == "ADDRESS":
        return bool(
            _CODE_LOOKUP.search(before)
            and _CODE_LOOKUP_AFTER.match(after)
            or _ROOM_ALIAS.fullmatch(text[start:end])
            and _CODE_ALIAS.match(after)
            or _PUBLIC_ADDRESS_AFTER.match(after)
        )
    if kind == "NAME":
        if _TITLE_HONORIFIC.match(text, start):
            return True
        role = _TITLE_WORD.match(text, start)
        if role and (
            _TITLE_BEFORE.search(before) or _TITLE_AFTER.match(text, role.end())
        ):
            return True
    return kind in {"NAME", "ORG"} and bool(_COMMON_BEFORE.search(before))
