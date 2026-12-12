"""Opt-in built-in non-PII detection packs (secrets, business/finance, URL, date, code)."""

from __future__ import annotations

import datetime as _dt
import re
from bisect import bisect_left
from typing import Literal

PackName = Literal["secrets", "business_finance", "url", "date", "code"]
PACK_NAMES: tuple[PackName, ...] = (
    "secrets",
    "business_finance",
    "url",
    "date",
    "code",
)

SECRETS_KINDS = frozenset({"PRIVATE_KEY", "CREDENTIAL_URL", "API_KEY", "JWT", "SECRET"})
BUSINESS_FINANCE_KINDS = frozenset(
    {"CONTRACT_ID", "CURRENCY", "PERCENTAGE", "FISCAL_PERIOD", "BUSINESS_METRIC"}
)
PACK_KINDS = SECRETS_KINDS | BUSINESS_FINANCE_KINDS | frozenset({"URL", "DATE", "CODE"})

# --- Secrets pack (strictly linear patterns) ---
_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]{0,32}PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z0-9 ]{0,32}PRIVATE KEY-----")
_CREDENTIAL_URL = re.compile(
    r"(?i)\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp|amqps|https?|ftps?|ldaps?)://"
    r"[^/\s:@\"'<>]{0,128}:[^/\s@\"'<>]{1,256}@[^\s\"'<>`]{1,256}"
)
_API_KEY = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"sk-(?:ant|proj|live|test)-[A-Za-z0-9_-]{16,200}"
    r"|sk-[A-Za-z0-9]{20,200}"
    r"|rk_(?:live|test)_[A-Za-z0-9]{16,200}"
    r"|sk_(?:live|test)_[A-Za-z0-9]{16,200}"
    r"|(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}"
    r"|github_pat_[A-Za-z0-9_]{22,200}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|xox[baprs]-[0-9A-Za-z-]{10,200}"
    r")(?![A-Za-z0-9_-])"
)
_JWT = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{4,512}\.eyJ[A-Za-z0-9_-]{4,2048}\.[A-Za-z0-9_-]{8,512}(?![A-Za-z0-9_-])"
)
_BEARER_SECRET = re.compile(
    r"(?i)\bBearer[ \t]+([A-Za-z0-9._~+/=-]{12,512})(?![A-Za-z0-9._~+/=-])"
)
_SECRET_KV = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"[\"']?(?:api[_-]?key|api[_-]?secret|secret[_-]?key|access[_-]?token|auth[_-]?token|"
    r"refresh[_-]?token|private[_-]?token|client[_-]?secret|signing[_-]?secret|"
    r"webhook[_-]?secret|db[_-]?password|database[_-]?password|password|passwd|pwd)[\"']?"
    r"[ \t]*[:=][ \t]*(?:\"([^\r\n\"]{6,256})\"|'([^\r\n']{6,256})'|([^\s,;\"'<>`]{6,256}))"
)
_TRIVIAL_SECRET_VALUES = frozenset(
    {"null", "none", "true", "false", "changeme", "example", "placeholder", "redacted"}
)

# --- Business & Finance pack ---
_KR_PARTICLE_END = (
    r"(?=$|[^가-힣]|(?:은|는|이|가|을|를|의|에|에서|으로|로|과|와|도|만|까지|부터|이나|나|입니다|이다|이며|이고|짜리)(?![가-힣]))"
)
_CURRENCY_SYMBOL = re.compile(
    r"(?<![A-Za-z0-9])(?:\$|€|£|¥|₩)[ \t]?(?:\d{1,3}(?:,\d{3}){1,6}|\d{1,20})(?:\.\d{1,8})?(?!\d)(?:[ \t]?[KMBTkmbt]\b)?"
)
_CURRENCY_CODE = re.compile(
    r"\b(?:USD|EUR|GBP|JPY|KRW|CNY|CAD|AUD|CHF|HKD|SGD)[ \t]+(?:\d{1,3}(?:,\d{3}){1,6}|\d{1,20})(?:\.\d{1,8})?(?!\d)(?:[ \t]?[KMBTkmbt]\b)?"
)
_CURRENCY_KR = re.compile(
    r"(?<![\d.,제])(?:\d{1,3}(?:,\d{3}){1,6}|\d{1,20})(?:\.\d{1,2})?[ \t]?(?:조|억|천만|백만|만)[ \t]?원" + _KR_PARTICLE_END
    + r"|(?<![\d.,제])(?:\d{1,3}(?:,\d{3}){1,6}|\d{1,20})(?:\.\d{1,2})?[ \t]?(?:조|억|천만|백만|만)(?![ \t]?(?:명|개|년|항|회|건|월|일|차|호|번|세|살|층|쪽|페이지|위|등|배|점|도|분|초|시|주|편|권|부|장|대|척|가지|곳|종|군데)|[가-힣])"
    + r"|(?<![\d.,])(?:\d{1,3}(?:,\d{3}){1,6}|\d{1,20})[ \t]?원" + _KR_PARTICLE_END
)
_PERCENTAGE = re.compile(r"(?<![\w.])(?:-?\d+(?:\.\d{1,4})?)%(?!\w)")
_FISCAL_PERIOD = re.compile(
    r"(?<![A-Za-z0-9])(?:FY[ \t]?20\d{2}|Q[1-4][ \t/-]?20\d{2}|20\d{2}[ \t/-]?Q[1-4])(?![A-Za-z0-9가-힣])"
    r"|(?<![A-Za-z0-9])20\d{2}년[ \t]?[1-4]분기" + _KR_PARTICLE_END
)
_CONTRACT_ID = re.compile(
    r"(?<![A-Za-z0-9_-])(?:INV|CNT|CTR|PO|RFQ|NDA|MSA|SOW|SO|SKU|DEAL)-[A-Z0-9]{2,16}(?:-[A-Z0-9]{1,12}){0,3}(?![A-Za-z0-9_-])"
)
_BUSINESS_METRIC = re.compile(
    r"(?i)(?<![A-Za-z0-9가-힣])"
    r"(?:매출액?|영업이익|순이익|계약금액|거래액|기업가치|투자금액|단가|"
    r"revenue|arr|mrr|ebitda|valuation|contract[ \t]+value|deal[ \t]+size|unit[ \t]+price)"
    r"[ \t]*[:：=][ \t]*((?:[^\r\n;,|\"\)\]]|,(?!\s)){1,60})"
)

# --- URL pack ---
_URL = re.compile(r"(?i)\bhttps?://[^\s<>\"'`]{2,1024}")

# --- Date pack ---
_DATE_ISO = re.compile(
    r"(?<!\d)((?:19|20)\d{2})([-/.])(0?[1-9]|1[0-2])\2(0?[1-9]|[12]\d|3[01])(?!\d)"
)
_DATE_KR = re.compile(
    r"(?<!\d)((?:19|20)\d{2})년[ \t]?(0?[1-9]|1[0-2])월[ \t]?(0?[1-9]|[12]\d|3[01])일"
)
_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "september": 9, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_DATE_EN = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"[ \t]+(0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?,?[ \t]+((?:19|20)\d{2})\b",
    re.IGNORECASE,
)

# --- Code pack ---
_UUID = re.compile(
    r"(?<![0-9A-Fa-f-])[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?![0-9A-Fa-f-])"
)
_PROJECT_CODE = re.compile(
    r"(?<![A-Za-z0-9_-])[A-Z]{2,6}-\d{3,10}(?![A-Za-z0-9_-])"
)


def _trim_url_end(text: str, start: int, end: int) -> int:
    """Trim trailing sentence punctuation and unmatched closing brackets from URLs."""
    while end > start:
        ch = text[end - 1]
        if ch in ".,;:!?":
            end -= 1
        elif ch == ")" and text[start:end].count(")") > text[start:end].count("("):
            end -= 1
        elif ch == "]" and text[start:end].count("]") > text[start:end].count("["):
            end -= 1
        elif ch == "}" and text[start:end].count("}") > text[start:end].count("{"):
            end -= 1
        else:
            break
    return end


def _valid_ymd(year: int, month: int, day: int) -> bool:
    try:
        _dt.date(year, month, day)
        return True
    except ValueError:
        return False


def _detect_pem_private_keys(text: str) -> list[tuple[int, int, str]]:
    """Strictly O(n log n) PEM private key detector using pre-indexed BEGIN/END markers."""
    if (
        "PRIVATE KEY-----" not in text
        or "-----BEGIN " not in text
        or "-----END " not in text
    ):
        return []
    ends = [(m.start(), m.end()) for m in _PEM_END.finditer(text)]
    if not ends:
        return []
    begins = [(m.start(), m.end()) for m in _PEM_BEGIN.finditer(text)]
    if not begins:
        return []
    end_starts = [s for s, _ in ends]
    hits: list[tuple[int, int, str]] = []
    last_end = 0
    for idx, (b_start, b_end) in enumerate(begins):
        if b_start < last_end:
            continue
        e_idx = bisect_left(end_starts, b_end)
        if e_idx >= len(ends):
            break
        e_start, e_end = ends[e_idx]
        if idx + 1 < len(begins) and begins[idx + 1][0] < e_start:
            continue
        body_len = e_start - b_end
        if 16 <= body_len <= 16384:
            hits.append((b_start, e_end, "PRIVATE_KEY"))
            last_end = e_end
    return hits


def _detect_secrets(
    text: str, kinds: frozenset[str] | None
) -> list[tuple[int, int, str]]:
    hits: list[tuple[int, int, str]] = []
    if kinds is None or "PRIVATE_KEY" in kinds:
        hits.extend(_detect_pem_private_keys(text))
    if (kinds is None or "CREDENTIAL_URL" in kinds) and "://" in text and "@" in text:
        for m in _CREDENTIAL_URL.finditer(text):
            end = _trim_url_end(text, m.start(), m.end())
            if end > m.start():
                hits.append((m.start(), end, "CREDENTIAL_URL"))
    if kinds is None or "API_KEY" in kinds:
        for m in _API_KEY.finditer(text):
            hits.append((m.start(), m.end(), "API_KEY"))
    if (kinds is None or "JWT" in kinds) and "eyJ" in text:
        for m in _JWT.finditer(text):
            hits.append((m.start(), m.end(), "JWT"))
    if kinds is None or "SECRET" in kinds:
        if "bearer" in text.lower():
            for m in _BEARER_SECRET.finditer(text):
                val = m.group(1)
                if val.lower() not in _TRIVIAL_SECRET_VALUES:
                    hits.append((m.start(1), m.end(1), "SECRET"))
        if ":" in text or "=" in text:
            for m in _SECRET_KV.finditer(text):
                grp = 1 if m.group(1) is not None else (2 if m.group(2) is not None else 3)
                val = m.group(grp)
                low = val.lower()
                if (
                    low in _TRIVIAL_SECRET_VALUES
                    or (val.startswith("${") and val.endswith("}"))
                    or (val.startswith("<") and val.endswith(">"))
                ):
                    continue
                hits.append((m.start(grp), m.end(grp), "SECRET"))
    return hits


def _detect_business_finance(
    text: str, kinds: frozenset[str] | None
) -> list[tuple[int, int, str]]:
    hits: list[tuple[int, int, str]] = []
    if kinds is None or "CONTRACT_ID" in kinds:
        if "-" in text:
            for m in _CONTRACT_ID.finditer(text):
                if any(ch.isdigit() for ch in m[0]):
                    hits.append((m.start(), m.end(), "CONTRACT_ID"))
    if kinds is None or "CURRENCY" in kinds:
        for pattern in (_CURRENCY_SYMBOL, _CURRENCY_CODE):
            for m in pattern.finditer(text):
                hits.append((m.start(), m.end(), "CURRENCY"))
        if any(unit in text for unit in ("원", "만", "억", "조")):
            for m in _CURRENCY_KR.finditer(text):
                if (
                    not m[0].endswith("원")
                    and m.start() >= 2
                    and text[m.start() - 2 : m.start()] == "제 "
                ):
                    continue
                hits.append((m.start(), m.end(), "CURRENCY"))
    if (kinds is None or "PERCENTAGE" in kinds) and "%" in text:
        for m in _PERCENTAGE.finditer(text):
            hits.append((m.start(), m.end(), "PERCENTAGE"))
    if kinds is None or "FISCAL_PERIOD" in kinds:
        for m in _FISCAL_PERIOD.finditer(text):
            hits.append((m.start(), m.end(), "FISCAL_PERIOD"))
    if (kinds is None or "BUSINESS_METRIC" in kinds) and (
        ":" in text or "=" in text or "：" in text
    ):
        for m in _BUSINESS_METRIC.finditer(text):
            raw_val = m.group(1)
            stripped = raw_val.rstrip(" \t.,")
            if stripped and any(ch.isdigit() for ch in stripped):
                hits.append((m.start(1), m.start(1) + len(stripped), "BUSINESS_METRIC"))
    return hits


def _detect_url(text: str, kinds: frozenset[str] | None) -> list[tuple[int, int, str]]:
    if (kinds is not None and "URL" not in kinds) or "://" not in text:
        return []
    hits: list[tuple[int, int, str]] = []
    for m in _URL.finditer(text):
        end = _trim_url_end(text, m.start(), m.end())
        if end > m.start() + 8:
            hits.append((m.start(), end, "URL"))
    return hits


def _detect_date(text: str, kinds: frozenset[str] | None) -> list[tuple[int, int, str]]:
    if kinds is not None and "DATE" not in kinds:
        return []
    hits: list[tuple[int, int, str]] = []
    for m in _DATE_ISO.finditer(text):
        if _valid_ymd(int(m.group(1)), int(m.group(3)), int(m.group(4))):
            hits.append((m.start(), m.end(), "DATE"))
    if "년" in text:
        for m in _DATE_KR.finditer(text):
            if _valid_ymd(int(m.group(1)), int(m.group(2)), int(m.group(3))):
                hits.append((m.start(), m.end(), "DATE"))
    for m in _DATE_EN.finditer(text):
        month = _MONTH_MAP[m.group(1).lower()]
        if _valid_ymd(int(m.group(3)), month, int(m.group(2))):
            hits.append((m.start(), m.end(), "DATE"))
    return hits


def _detect_code(text: str, kinds: frozenset[str] | None) -> list[tuple[int, int, str]]:
    if (kinds is not None and "CODE" not in kinds) or "-" not in text:
        return []
    hits: list[tuple[int, int, str]] = []
    for m in _UUID.finditer(text):
        hits.append((m.start(), m.end(), "CODE"))
    for m in _PROJECT_CODE.finditer(text):
        hits.append((m.start(), m.end(), "CODE"))
    return hits


def detect_packs(
    text: str,
    packs: tuple[PackName, ...],
    kinds: frozenset[str] | None,
) -> list[tuple[int, int, str]]:
    """Run selected built-in non-PII packs over text (tokens already blanked)."""
    if not packs or not text:
        return []
    hits: list[tuple[int, int, str]] = []
    if "secrets" in packs:
        hits.extend(_detect_secrets(text, kinds))
    if "business_finance" in packs:
        hits.extend(_detect_business_finance(text, kinds))
    if "url" in packs:
        hits.extend(_detect_url(text, kinds))
    if "date" in packs:
        hits.extend(_detect_date(text, kinds))
    if "code" in packs:
        hits.extend(_detect_code(text, kinds))
    return hits
