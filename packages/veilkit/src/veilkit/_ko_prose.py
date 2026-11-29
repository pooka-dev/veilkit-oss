"""Candidate rules for Korean administrative and meeting prose."""

import re
from collections.abc import Iterator

_SURNAMES = "강고곽구권김나남노류문민박배백서석성손송신심안양엄오우유윤이임장전정조주지진차채천최추하한허홍황"
_TITLE = (
    r"(?:님|씨|위원장|위원|팀장|과장|주무관|사무관|연구원|박사|교수)"
    r"(?:이|가|은|는|과|와|도|에게|께)?(?![\w@])"
)
_PERSON_WORD = re.compile(
    rf"(?<![\w@])(?P<name>[{_SURNAMES}][가-힣]{{2}})"
    rf"(?P<particle>에게|께|이|가|은|는|과|와|을|를|도)?(?:(?![\w@])|(?={_TITLE}))"
)
_PERSON_LEFT = re.compile(
    r"(?<!\w)(?:담당자|작성자|검토자|신청인|신청자|참석자|발언자|발표자|"
    r"제안자|수신인|의장|소속)[ \t]*(?:[:=：＝][ \t]*)?$"
)
_PERSON_TITLE = re.compile(rf"[ \t]*{_TITLE}")
_PERSON_BOUNDARY = re.compile(r"[\r\n.!?;]")
_PERSON_ACTION = re.compile(
    r"(?<!\w)(?:검토|확인|보고|발언|설명|제안|제출|발표|질의|요청|참석)"
    r"(?:했다|하였다|합니다|했습니다|할|하고|하며|하기로)(?!\w)"
    r"|(?<!\w)(?:읽었다|읽었고|말했다|말하며|답했다|서명했다)(?!\w)"
)
_NONPERSON = frozenset(
    {
        "강의실",
        "고객사",
        "공문서",
        "내부자",
        "담당자",
        "대리인",
        "문서팀",
        "박물관",
        "보고서",
        "신청서",
        "신청인",
        "연구소",
        "연구원",
        "이메일",
        "이사회",
        "인사팀",
        "임시안",
        "자료팀",
        "정기회",
        "조사단",
        "참석자",
        "총무팀",
        "홍보팀",
        "회의록",
    }
)
_CONSONANT_PARTICLES = frozenset({"이", "은", "과", "을"})
_VOWEL_PARTICLES = frozenset({"가", "는", "와", "를"})

_ORG = re.compile(
    r"(?<![\w@])(?P<org>[가-힣]{2,20}?(?:대학병원|대학교|연구소|연구원|진흥원|"
    r"교육청|위원회|재단|협회|공단|공사|센터))"
    r"(?:으로|에서|에게|에는|와|과|이|가|은|는|을|를|에|의|도|로)?(?![\w@])"
)
_GENERIC_ORG = frozenset(
    {
        "고객센터",
        "기술센터",
        "민원센터",
        "운영위원회",
        "지원센터",
        "안내센터",
        "인사위원회",
    }
)

_SPACE = r"[ \t]{1,8}"
_ADMIN = (
    r"(?:(?:서울(?:특별)?|(?:부산|대구|인천|광주|대전|울산)(?:광역)?|세종(?:특별자치)?)시"
    r"|(?:경기|충청[남북]|전라[남북]|경상[남북]|(?:강원|전북|제주)(?:특별자치)?)도)"
)
_DISTRICT = r"[가-힣0-9]{1,12}(?:시|군|구|읍|면|동|리|가)"
_ROAD = r"[가-힣0-9·.-]{1,20}(?:대로|로|길)"
_LOT = r"[가-힣0-9]{1,12}(?:동|리|가)"
_NUMBER = r"[1-9][0-9]{0,4}(?:-[1-9][0-9]{0,4})?"
_ADDRESS = re.compile(
    rf"(?<![\w@])(?P<address>(?:{_ADMIN}(?:{_SPACE}{_DISTRICT}){{0,3}}"
    rf"|[가-힣]{{1,12}}시(?:{_SPACE}{_DISTRICT}){{1,2}})"
    rf"{_SPACE}(?:{_ROAD}{_SPACE}|{_LOT}{_SPACE}(?:산(?:{_SPACE})?)?){_NUMBER})"
    r"(?:입니다|이었다|이다|으로|에서|에는|에|로|까지|부터|의)?(?!\w|[.-][0-9])"
)


def _person_matches(text: str) -> Iterator[tuple[int, int, str]]:
    for match in _PERSON_WORD.finditer(text):
        name = match["name"]
        if name in _NONPERSON:
            continue
        if _PERSON_TITLE.match(text, match.end("name")) or _PERSON_LEFT.search(
            text, max(0, match.start() - 24), match.start()
        ):
            yield *match.span("name"), "NAME"
            continue
        particle = match["particle"]
        if particle is None:
            continue
        has_final_consonant = (ord(name[-1]) - ord("가")) % 28 != 0
        if (particle in _CONSONANT_PARTICLES and not has_final_consonant) or (
            particle in _VOWEL_PARTICLES and has_final_consonant
        ):
            continue
        start = match.end()
        end = min(len(text), start + 48)
        boundary = _PERSON_BOUNDARY.search(text, start, end)
        if boundary is not None:
            end = boundary.start()
        if _PERSON_ACTION.search(text, start, end):
            yield *match.span("name"), "NAME"


def prose_matches(
    text: str, kinds: frozenset[str] | None
) -> Iterator[tuple[int, int, str]]:
    if kinds is None or "NAME" in kinds:
        yield from _person_matches(text)
    if kinds is None or "ORG" in kinds:
        for match in _ORG.finditer(text):
            if match["org"] not in _GENERIC_ORG:
                yield *match.span("org"), "ORG"
    if kinds is None or "ADDRESS" in kinds:
        for match in _ADDRESS.finditer(text):
            yield *match.span("address"), "ADDRESS"
