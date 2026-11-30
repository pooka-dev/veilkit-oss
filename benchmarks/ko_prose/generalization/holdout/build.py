"""Build the synthetic holdout without importing VeilKit or any detector."""

import argparse
import itertools
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

DESTINATION = Path(__file__).with_name("corpus.jsonl")
ENTITY_KINDS = ("PERSON", "ORG", "ADDRESS")
_PARTICLE = re.compile(
    r"^(으로|로|이였다|이었다|였다|이라고|라고|이라는|라는|은|는|이|가|을|를|과|와)(?!\w)"
)
_PAIRS = (
    ("은", "는"),
    ("이", "가"),
    ("을", "를"),
    ("과", "와"),
    ("이었다", "였다"),
    ("이라고", "라고"),
    ("이라는", "라는"),
)
_DIGIT_READING = dict(zip("0123456789", "영일이삼사오육칠팔구", strict=True))

POSITIVE = {
    "exhibit-intake": (
        "입고 도장을 찍은 이는 «PERSON»이었다. 이관처로 적힌 곳은 «ORG» 한 곳뿐이다.",
        "매듭을 푼 사람은 «PERSON»이며, 상자에는 반송 좌표 «ADDRESS»만 남았다.",
        "낡은 그림을 «ORG»에 넘긴다. 빈 틀은 «ADDRESS»로 되돌려 보낸다.",
    ),
    "incident-ledger": (
        "21시 대체 연락망 — «ORG»에서 주관하고, 관제 교대자는 «PERSON»으로 적혔다.",
        "누수 센서가 꺼졌다. 마지막 현장 확인은 «ADDRESS»에서 «PERSON»이 수행했다.",
        "🧯 패치 직전 «ADDRESS» 쪽 퓨즈가 나갔다고 «ORG» 측이 알림을 남겼다.",
    ),
    "enrollment-docket": (
        "대독을 «PERSON»에게 부탁했다가 «ORG» 쪽에 원고도 돌려주었다.",
        "수료증의 수령인은 «PERSON»이고, 봉투를 두고 간 위치는 «ADDRESS»였다.",
        "수강표에는 «ORG» 명의의 확인과 «ADDRESS»라는 방문지 표기가 나란히 있다.",
    ),
    "custody-log": (
        "철제 서랍의 인수는 «ORG»가 맡았다. 무게를 잰 사람으로는 «PERSON»을 남긴다.",
        "차량이 들어오지 못해 «PERSON» 앞으로 보낸 짐을 «ADDRESS»에 임시로 내려놓았다.",
        "사진에 적힌 «ADDRESS»를 확인하여 «ORG» 측 당직실에 회신한다.",
    ),
    "access-audit": (
        "audit log / 승인 서명 «PERSON» / 권한을 돌려받은 법인 «ORG» / timeout",
        "읽기 권한의 최종 소유자(«PERSON»)가 장비를 «ADDRESS»에 두었다고 보고했다.",
        "handoff / «ORG»에 처리권을 넘겼으며 주소란의 «ADDRESS»도 함께 인계함.",
    ),
    "field-dispatch": (
        "배터리를 회수하러 간 «PERSON» 또는 «ORG» 소속 작업자 중 한 사람의 확인을 받는다.",
        "📍 현장 인계: «ADDRESS» 앞, «PERSON» 앞으로 보관. 두 번째 상자는 이미 출발했다.",
        "«ORG»에서 통행이 막혔다고 했다. 우회한 뒤 «ADDRESS» 안쪽에서 계측을 멈춘다.",
    ),
}

PUBLIC = {
    "roles-index": "색인에 따라 직함 «PUBLIC_TITLE», 공용어 «COMMON», 공개 식별값 «PUBLIC_CODE», 위치 표기 «PUBLIC_PLACE»를 복사한다.",
    "label-proof": "«PUBLIC_TITLE»이라고 인쇄하고 «COMMON» 밑에 «PUBLIC_CODE»를 넣는다. «PUBLIC_PLACE»는 안내판에 쓴다.",
    "glossary-card": "‘«COMMON»’을 뜻풀이에, ‘«PUBLIC_TITLE»’을 직무란에 적는다. 검색 예시는 «PUBLIC_PLACE»와 «PUBLIC_CODE»다.",
    "channel-banner": "«PUBLIC_PLACE» 공개 게시판: «PUBLIC_CODE» 조회. 문의: «PUBLIC_TITLE». 사용 메뉴: «COMMON».",
    "inventory-help": "«PUBLIC_CODE»에 연결되는 기능은 «COMMON»이다. «PUBLIC_TITLE» 옆에 «PUBLIC_PLACE»를 고정한다.",
    "distribution-label": "표지에는 «PUBLIC_PLACE»만 표시하고, «PUBLIC_TITLE»에게 «COMMON»이 든 공개품번 «PUBLIC_CODE»를 준다.",
    "public-tour": "«PUBLIC_TITLE»님, «PUBLIC_PLACE» 쪽부터 돌아보세요. «COMMON» 화면에서 «PUBLIC_CODE»를 고르면 됩니다.",
    "threshold-note": "공개 품번은 «PUBLIC_CODE»이다. 분류상 «COMMON», 담당 직함 «PUBLIC_TITLE», 공개 장소 «PUBLIC_PLACE»로 기입한다.",
    "registry-layout": "📌 [«PUBLIC_CODE»] 구획은 «PUBLIC_PLACE»이고, «PUBLIC_TITLE»은 사람 이름 칸에서 제외한다. 범주는 «COMMON»이다.",
}

SURNAMES = [
    "설",
    "마",
    "길",
    "탁",
    "진",
    "양",
    "옥",
    "용",
    "두",
    "사",
    "연",
    "엄",
    "좌",
    "추",
    "배",
    "최",
    "갈",
    "편",
    "제갈",
    "독고",
    "남궁",
    "황보",
    "동방",
    "선우",
    "서문",
]
GIVEN_FIRST = [
    "결",
    "미",
    "초",
    "지",
    "여",
    "현",
    "늘",
    "별",
    "기",
    "완",
    "비",
    "림",
    "래",
    "잎",
    "수",
    "해",
    "이",
    "고",
    "유",
    "루",
    "선",
    "준",
    "한",
    "단",
]
GIVEN_LAST = ["단", "솔", "담", "윤", "온", "람", "혜", "늘", "림", "산", "륜", "원"]
ROOTS = [
    "여울",
    "둥치",
    "날개",
    "잔결",
    "갯솜",
    "자갈",
    "달비",
    "뜰빛",
    "우물",
    "미루",
    "햇등",
    "돌섬",
    "잎새",
    "연못",
    "누렁",
    "포물",
    "가람",
    "옹달",
    "물비",
    "새돌",
    "고개",
    "열매",
    "자람",
    "바람",
]
MODIFIERS = ["바른빛", "새봄", "느린물", "고운돌", "갈피", "옆길", "작은섬", "먼별"]
ORG_SUFFIXES = (
    "상생 협의회",
    "보존연대",
    "매듭실",
    "문화운영단",
    "기록 보관소",
    "(재) 협력기금",
    "운영협동조합",
    "재료검사원",
    "조율 작업소",
)
REGIONS = (
    "충청북도",
    "전북",
    "부산광역시",
    "울산광역시",
    "강원특별자치도",
    "충남",
    "세종특별자치시",
    "전라남도",
    "인천광역시",
)
TITLE_ROOTS = [
    "조율",
    "검수",
    "열람",
    "도서",
    "당직",
    "운반",
    "순환",
    "기록",
    "정비",
    "채록",
    "전달",
    "점검",
]
TITLES = ["위원", "관", "담당", "원", "사", "감", "조교", "주무관", "보조"]
COMMON_ROOTS = [
    "자료",
    "등재",
    "폐기",
    "복원",
    "대여",
    "색인",
    "전시",
    "봉인",
    "고정",
    "공지",
    "당번",
    "배차",
]
COMMON_SUFFIXES = [
    "처리",
    "안내",
    "회신",
    "창구",
    "화면",
    "수량",
    "목록",
    "비용",
    "시각",
]
PLACES = [
    "울산",
    "청주",
    "춘천",
    "익산",
    "진주",
    "군산",
    "안동",
    "논산",
    "포항",
    "봉화",
    "목포",
    "인천",
]


def entity_values():
    people = itertools.product(GIVEN_FIRST, GIVEN_LAST)
    names, orgs, addresses = [], [], []
    for index, (first, last) in enumerate(itertools.islice(people, 108)):
        family = SURNAMES[(index * 11) % len(SURNAMES)]
        person = f"{family}{first}{last}"
        if index % 13 == 4:
            person = f"{family}{first}"
        elif index % 19 == 8:
            person = unicodedata.normalize("NFD", person)
        elif index % 11 == 7:
            person = f"{family} {first}{last}"
        names.append(person)

        district = ROOTS[index % len(ROOTS)]
        qualifier = MODIFIERS[index // len(ROOTS)]
        orgs.append(f"{district}{qualifier} {ORG_SUFFIXES[index % len(ORG_SUFFIXES)]}")

        region = REGIONS[index % len(REGIONS)]
        number = 770 + index
        forms = (
            f"{region} {district}구 {qualifier}길 {number}-{index % 9 + 1} 지하 2층",
            f"{district}읍 {qualifier}리 산 {number}-2번지",
            f"{region} {district}시 {qualifier}로 {number}, 실험동 203호",
            f"{district}로{number}번길 9, 101동 1704호",
            f"{region}{district}군{qualifier}면 {number}-7",
            f"{region} {district}동 {qualifier}로 {number}",
        )
        addresses.append(forms[index % len(forms)])
    return dict(zip(ENTITY_KINDS, map(iter, (names, orgs, addresses)), strict=True))


def public_values(group, variant):
    root = COMMON_ROOTS[variant]
    place = PLACES[variant]
    serial = 920 + 12 * group + variant
    codes = (
        f"GLZ-{serial:05d}",
        f"검수-{serial:04d}-Q",
        f"AX/{serial}-17",
        f"{place}시 물무늬로 {serial}",
        f"비축 {serial}동 701호",
        f"00{serial:04d}-HX",
        f"SW_{serial:05d}_Z",
        f"{place}시 솔비로 {serial}-3",
        f"L27.{serial}.9",
    )
    return {
        "PUBLIC_TITLE": TITLE_ROOTS[variant] + TITLES[group],
        "COMMON": f"{root} {COMMON_SUFFIXES[group]}",
        "PUBLIC_CODE": codes[group],
        "PUBLIC_PLACE": f"{place} {MODIFIERS[group % len(MODIFIERS)]} 둘레터",
    }


def agree_particle(value, tail):
    match = _PARTICLE.match(tail)
    last = unicodedata.normalize("NFC", value)[-1]
    last = _DIGIT_READING.get(last, last)
    if match is None or not "가" <= last <= "힣":
        return tail
    final = (ord(last) - 0xAC00) % 28
    particle = match[0]
    if particle in {"으로", "로"}:
        replacement = "으로" if final not in {0, 8} else "로"
    else:
        pair = next((pair for pair in _PAIRS if particle in pair), None)
        if pair is None:
            return tail
        replacement = pair[0 if final else 1]
    return replacement + tail[match.end() :]


def render(
    case_id,
    family,
    cluster,
    template,
    values,
    language="ko",
    *,
    correct_particles=False,
):
    parts = template.replace("»", "«").split("«")
    text, spans, public = parts[0], [], []
    for kind, tail in zip(parts[1::2], parts[2::2], strict=True):
        value = values[kind]
        span = [kind, len(text), len(text) + len(value)]
        (spans if kind in ENTITY_KINDS else public).append(span)
        text += value + (agree_particle(value, tail) if correct_particles else tail)
    return {
        "id": case_id,
        "split": "holdout",
        "language": language,
        "region": "KR",
        "marked": False,
        "family": family,
        "cluster": cluster,
        "text": text,
        "spans": spans,
        "public": public,
    }


def rows(*, correct_particles=False):
    pool = entity_values()
    for family, templates in POSITIVE.items():
        for group, template in enumerate(templates, start=1):
            kinds = [kind for kind in ENTITY_KINDS if f"«{kind}»" in template]
            cluster = f"{family}-{group}"
            for variant in range(1, 10):
                values = {kind: next(pool[kind]) for kind in kinds}
                language = "mixed" if " / " in template else "ko"
                yield render(
                    f"{cluster}-{variant:02d}",
                    family,
                    cluster,
                    template,
                    values,
                    language,
                    correct_particles=correct_particles,
                )
    for group, (cluster, template) in enumerate(PUBLIC.items()):
        for variant in range(12):
            yield render(
                f"{cluster}-{variant + 1:02d}",
                "public-controls",
                cluster,
                template,
                public_values(group, variant),
                correct_particles=correct_particles,
            )
    assert all(next(values, None) is None for values in pool.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--correct-particles", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.correct_particles and (
        args.output is None or args.output.resolve() == DESTINATION.resolve()
    ):
        parser.error("--correct-particles requires a separate --output")
    output = args.output or DESTINATION
    records = list(rows(correct_particles=args.correct_particles))
    assert len(records) == len({row["id"] for row in records}) == 270
    assert len(records) == len({row["text"] for row in records})
    assert Counter(
        kind for row in records for kind, *_ in row["spans"]
    ) == dict.fromkeys(ENTITY_KINDS, 108)
    assert Counter(
        kind for row in records for kind, *_ in row["public"]
    ) == dict.fromkeys(public_values(0, 0), 108)
    for kind in ENTITY_KINDS:
        assert (
            len(
                {
                    row["text"][start:end]
                    for row in records
                    for label, start, end in row["spans"]
                    if label == kind
                }
            )
            == 108
        )
    content = "".join(
        json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
        for row in records
    )
    if args.check:
        if output.read_bytes() != content.encode():
            raise SystemExit("Holdout does not match its generator")
    else:
        output.write_bytes(content.encode())


if __name__ == "__main__":
    main()
