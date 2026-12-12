"""English and Korean labels for values that require record context."""

import re
from collections.abc import Iterator
from itertools import chain, pairwise

from ._regions import REGIONAL_KINDS, labeled_id_length

# The value ends at the next field or record separator. Commas can be part of it.
_LABEL = re.compile(
    r'(?:^|[,;\r\n|{]|[.!?](?=[ \t])|(?<![ \t])[ ]*+\t)[ \t]*+(?P<quote>["\']?)'
    r"(?P<label>[^\W\d_][\w ()/'’\-]{0,47}?)\.?(?P=quote)[ \t]*+[:=：＝]"
)
_LABEL_SPACE = re.compile(r"[ \t_-]+")
_RECORD_END = re.compile(r"[;\r\n|\t]")
_QUOTED_KEY_END = re.compile(r"[,}\];\r\n|\t]")
_QUOTED = re.compile(r'(?P<quote>["\'])(?P<value>(?:\\[^\r\n]|[^\\\r\n])*?)(?P=quote)')
_IDENTIFIER_FIELDS = REGIONAL_KINDS | {"EMAIL", "PASSPORT", "DRIVER_LICENSE"}

_FIELDS = {
    "NAME": (
        (
            "name|full name|given name|first name|last name|family name|surname|"
            "legal name|patient name|employee name|customer name|contact name"
        ),
        "이름|성명|실명|환자 이름|환자명|직원명|고객명|담당자명",
    ),
    "ADDRESS": (
        (
            "address|home address|street address|residential address|mailing address|"
            "shipping address|billing address|address line 1|address line 2|"
            "apartment|apartment number|apt|apt no|suite number"
        ),
        "주소|자택 주소|거주지 주소|도로명 주소|도로명주소|지번 주소|상세 주소|상세주소|배송지|청구지",
    ),
    "POSTCODE": ("postcode|post code|postal code|zip|zip code", "우편번호|우편 번호"),
    "DATE_OF_BIRTH": ("dob|date of birth|birth date|birthday", "생년월일|출생일|생일"),
    "PLACE_OF_BIRTH": ("place of birth|birthplace", "출생지|출생 장소"),
    "LOCATION": (
        "location|home location|gps|coordinates|gps coordinates|latitude|longitude",
        "위치|위치 정보|위치정보|좌표|gps 좌표|위도|경도",
    ),
    "PHONE": (
        "phone|phone number|telephone|telephone number|mobile phone|mobile number|fax number",
        "전화|전화번호|전화 번호|휴대폰|휴대폰 번호|휴대전화번호|연락처|팩스 번호",
    ),
    "EMAIL": ("email|email address|e-mail address", "이메일|메일 주소|이메일 주소"),
    "IP": ("ip|ip address|ipv4|ipv6", "ip 주소|아이피 주소"),
    "MAC": ("mac|mac address", "mac 주소|맥 주소"),
    "PASSPORT": (
        "passport|passport number|passport no",
        "여권|여권번호|여권 번호",
    ),
    "DRIVER_LICENSE": (
        (
            "driver license|driver license number|drivers license|drivers license number|"
            "driver licence|driver licence number|drivers licence|drivers licence number|"
            "driving licence|driving licence number"
        ),
        "운전면허번호|운전면허 번호|운전면허증 번호",
    ),
    "VEHICLE_ID": (
        "vehicle registration|vehicle registration number|license plate|licence plate",
        "차량번호|차량 번호|자동차 등록번호|차량 등록번호",
    ),
    "NATIONAL_ID": (
        "national id|national id number|national identity number",
        "국가 식별번호",
    ),
    "EMPLOYEE_ID": (
        "employee id|employee number|staff id|personnel number",
        "사번|직원 번호|직원번호",
    ),
    "CUSTOMER_ID": (
        "customer id|customer number|client id|member id",
        "고객번호|고객 번호|고객 id|회원 번호|회원번호",
    ),
    "PATIENT_ID": (
        "patient id|patient number|medical record number|mrn",
        "환자번호|환자 번호|의무기록번호",
    ),
    "ONLINE_ID": (
        (
            "user id|user identifier|online identifier|username|account id|profile id|"
            "screen name|social media handle"
        ),
        "사용자 id|사용자 식별자|사용자명|계정명|온라인 식별자|소셜 미디어 계정",
    ),
    "COOKIE_ID": ("cookie|cookie id|cookie identifier", "쿠키|쿠키 id|쿠키 식별자"),
    "DEVICE_ID": (
        "device id|device identifier|advertising id|advertising identifier|imei|idfa|gaid",
        "기기 id|기기 식별자|장치 식별자|광고 id|광고 식별자|imei",
    ),
    "ACCOUNT": (
        "bank account|bank account number|account number",
        "계좌|계좌 번호|계좌번호|은행 계좌",
    ),
    "BIZNO": (
        "business registration number|korean business registration number",
        "사업자등록번호|사업자 등록번호|사업자번호",
    ),
    "RRN": (
        "resident registration number|korean resident registration number",
        "주민등록번호|주민 등록번호|주민번호|외국인등록번호|외국인 등록번호",
    ),
    "US_SSN": ("ssn|social security number", "ssn|미국 사회보장번호"),
    "UK_NINO": (
        "nino|national insurance number|ni number",
        "nino|영국 국민보험번호",
    ),
    "UK_NHS_NUMBER": ("nhs number|nhs no", "nhs 번호"),
    "CA_SIN": ("sin|social insurance number", "sin|캐나다 사회보험번호"),
    "AU_TFN": ("tfn|tax file number", "tfn|호주 납세자 번호"),
    "IE_PPSN": (
        "ppsn|pps number|personal public service number",
        "ppsn|아일랜드 공공서비스 번호",
    ),
    "ES_DNI": ("dni|nif|spanish dni", "dni|nif|스페인 신분증 번호"),
    "ES_NIE": ("nie|spanish nie", "nie|스페인 외국인 식별번호"),
}
_SENSITIVE_FIELDS = {
    "HEALTH": (
        (
            "diagnosis|health data|data concerning health|medical condition|health condition|"
            "medical history|medication|physical health|mental health|health record|test result"
        ),
        "진단|진단명|진단 결과|질환|건강 상태|건강 정보|건강정보|병력|복용약|정신건강|검사 결과",
    ),
    "BIOMETRIC": (
        (
            "biometric id|biometric data|biometric identifier|biometric template|"
            "fingerprint|fingerprint id|faceprint|voiceprint"
        ),
        "생체 식별자|생체정보|생체 정보|지문|지문 식별자|안면 특징|성문",
    ),
    "GENETIC": (
        "genetic data|genetic test result|genetic profile|dna profile",
        "유전정보|유전 정보|유전자 검사 결과|dna 프로필",
    ),
    "ETHNIC_ORIGIN": (
        "race|ethnicity|racial origin|ethnic origin|racial or ethnic origin",
        "인종|민족|민족적 출신|인종 또는 민족적 출신",
    ),
    "POLITICAL_OPINION": (
        "political opinion|political opinions|political affiliation|political views",
        "정치적 견해|정치적 의견|정치 성향|정당 가입",
    ),
    "RELIGION_OR_BELIEF": (
        (
            "religion|religious belief|religious beliefs|philosophical belief|"
            "philosophical beliefs|religious or philosophical beliefs"
        ),
        "종교|종교적 신념|철학적 신념",
    ),
    "UNION_MEMBERSHIP": (
        "union membership|trade union membership|labor union membership",
        "노조 가입|노동조합 가입|노동조합 가입 여부",
    ),
    "SEXUAL_ORIENTATION": ("sexual orientation", "성적 지향|성적지향"),
    "SEX_LIFE": ("sex life|sexual life", "성생활|성 생활"),
    "CRIMINAL_RECORD": (
        "criminal record|criminal conviction|criminal convictions|criminal offence|criminal offense",
        "범죄경력|범죄 경력|전과|형사 유죄 판결",
    ),
}


def _labels(fields: dict[str, tuple[str, str]]) -> dict[str, dict[str, str]]:
    return {
        language: {
            _LABEL_SPACE.sub(" ", label): kind
            for kind, translations in fields.items()
            for label in translations[index].split("|")
        }
        for index, language in enumerate(("en", "ko"))
    }


FIELD_KINDS = frozenset(_FIELDS) | frozenset(_SENSITIVE_FIELDS)
# Records repeat a few labels. The bound keeps unique keys from growing the cache.
_LABEL_CACHE_SIZE = 256
_LABELS = _labels(_FIELDS)
_SENSITIVE_LABELS = _labels(_SENSITIVE_FIELDS)


def field_matches(
    text: str,
    languages: tuple[str, ...],
    sensitive_fields: bool,
    kinds: frozenset[str] | None,
) -> Iterator[tuple[int, int, str]]:
    if not languages or (kinds is not None and FIELD_KINDS.isdisjoint(kinds)):
        return
    if not ("：" in text or ":" in text or "=" in text or "＝" in text):
        return
    quoted_until = 0
    # Labels repeat in records. The cache lives only for this call.
    label_kinds: dict[str, str | None] = {}
    for field, following in pairwise(chain(_LABEL.finditer(text), (None,))):
        if field.start() < quoted_until:
            continue
        end = following.start() if following is not None else len(text)
        start = field.end()
        while start < end and text[start] in " \t":
            start += 1
        if quoted := _QUOTED.match(text, start):
            start, end = quoted.span("value")
            quoted_until = quoted.end()
        else:
            delimiters = _QUOTED_KEY_END if field["quote"] else _RECORD_END
            boundary = delimiters.search(text, start, end)
            if boundary is not None:
                end = boundary.start()

        raw = field["label"]
        if raw in label_kinds:
            kind = label_kinds[raw]
        else:
            label = raw.strip().casefold().replace("'", "").replace("’", "")
            label = _LABEL_SPACE.sub(" ", label)
            kind = _field_kind(label, languages, sensitive_fields)
            if len(label_kinds) < _LABEL_CACHE_SIZE:
                label_kinds[raw] = kind
        if kind is None or (kinds is not None and kind not in kinds):
            continue
        original = text[start:end]
        value = original.strip()
        if quoted is None and kind in _IDENTIFIER_FIELDS:
            value = value.removesuffix(".")
        length = labeled_id_length(kind, value) if value else 0
        if length:
            start += len(original) - len(original.lstrip())
            yield start, start + length, kind


def _field_kind(
    label: str, languages: tuple[str, ...], sensitive_fields: bool
) -> str | None:
    for language in languages:
        if kind := _LABELS[language].get(label):
            return kind
        if sensitive_fields and (kind := _SENSITIVE_LABELS[language].get(label)):
            return kind
    return None
