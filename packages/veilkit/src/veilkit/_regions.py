"""Universal identifier rules and the structured rules of each region."""

import calendar
import re
from collections.abc import Iterator

_ASCII = re.ASCII | re.IGNORECASE
_SEPARATORS = re.compile(r"[- \t]")
_SSN = re.compile(r"(?<!\w)[0-9]{3}-[0-9]{2}-[0-9]{4}(?!\w)", re.ASCII)
_NINO = re.compile(
    r"(?<!\w)[ABCEGHJKLMNOPRSTWXYZ][ABCEGHJKLMNPRSTWXYZ]"
    r"(?:[ \t]?[0-9]{2}){3}[ \t]?[A-D](?!\w)",
    _ASCII,
)
_DNI = re.compile(r"(?<!\w)[0-9]{8}[- \t]?[A-Z](?!\w)", _ASCII)
_NIE = re.compile(r"(?<!\w)[XYZ][- \t]?[0-9]{7}[- \t]?[A-Z](?!\w)", _ASCII)
_NANP = re.compile(
    r"(?<![\w+])(?:"
    r"\+1[ .-]?[2-9][0-9]{2}[ .-]?[2-9][0-9]{2}[ .-]?[0-9]{4}"
    r"|(?:\+1[ .-]?)?\([2-9][0-9]{2}\)[ .-]?[2-9][0-9]{2}[ .-]?[0-9]{4}"
    r"|(?:1[ .-])?[2-9][0-9]{2}[ .-][2-9][0-9]{2}[ .-][0-9]{4}"
    r")(?![0-9])(?:[ \t]*(?:ext\.?|x|#)[ \t]*[0-9]{1,6}(?![0-9]))?",
    _ASCII,
)
_UK_AREA_CODES = "|".join(
    rf"\(0[12][0-9]{{{length - 2}}}\)(?:[ .-]?[0-9]){{{11 - length}}}"
    for length in range(3, 7)
)
_UK_PHONE = re.compile(
    r"(?<![\w+])(?:(?:\+44[ .-]?(?:\(0\)[ .-]?)?|0)"
    rf"[12378](?:[ .-]?[0-9]){{9}}|{_UK_AREA_CODES})(?![0-9])",
    re.ASCII,
)
_AU_PHONE = re.compile(
    r"(?<![\w+])(?:(?:\+61[ .-]?(?:\(0\)[ .-]?)?|0)[23478]|\(0[2378]\))"
    r"(?:[ .-]?[0-9]){8}(?![0-9])",
    re.ASCII,
)
_EU_PHONE = re.compile(
    r"(?<![\w+])\+(?:33(?:[ -]?\(0\))?(?:[ .-]?[0-9]){9}"
    r"|353[ .-]?(?:\(0\)[ .-]?)?(?:1(?:[ .-]?[0-9]){7}|[2-9](?:[ -]?[0-9]){7,8})"
    r"|(?:35[1246789]|37[0-2]|38[56]|42[013]|3[0-2469]|4[0356789])"
    r"(?:[ -]?\(0\))?(?:[ -]?[0-9]){7,12})(?![0-9]|\.[0-9])",
    re.ASCII,
)
_CA_POSTCODE = re.compile(
    r"(?<!\w)[ABCEGHJ-NPRSTVXY][0-9][ABCEGHJ-NPRSTV-Z][ \t]?"
    r"[0-9][ABCEGHJ-NPRSTV-Z][0-9](?!\w)",
    _ASCII,
)
_UK_POSTCODE = re.compile(
    r"(?<!\w)(?:GIR[ \t]*+0AA|[A-PR-UWYZ][A-HK-Y]?[0-9][A-Z0-9]?"
    r"[ \t]*+[0-9][ABD-HJLNP-UW-Z]{2})(?!\w)",
    _ASCII,
)
_MAC = re.compile(
    r"(?<![0-9A-F:-])[0-9A-F]{2}([:-])[0-9A-F]{2}(?:\1[0-9A-F]{2}){4}"
    r"(?![0-9A-F:-])",
    _ASCII,
)
# A separator pair is rare in prose, unlike the hex letters that start a MAC.
_MAC_HINTS = tuple(
    (separator, re.compile(rf"{separator}[0-9A-F]{{2}}{separator}", _ASCII))
    for separator in ":-"
)
_IBAN_LENGTHS = {
    "AT": 20,
    "BE": 16,
    "BG": 22,
    "CY": 28,
    "CZ": 24,
    "DE": 22,
    "DK": 18,
    "EE": 20,
    "ES": 24,
    "FI": 18,
    "FR": 27,
    "GB": 22,
    "GR": 27,
    "HR": 21,
    "HU": 28,
    "IE": 22,
    "IS": 26,
    "IT": 27,
    "LI": 21,
    "LT": 20,
    "LU": 20,
    "LV": 21,
    "MT": 31,
    "NL": 18,
    "NO": 15,
    "PL": 28,
    "PT": 25,
    "RO": 24,
    "SE": 24,
    "SI": 19,
    "SK": 24,
}


# Scanning for the check digits first skips letters quickly. The two letters
# before them must start a word.
_IBAN_CHECK = re.compile(
    r"[0-9](?<=(?<![0-9A-Za-z_])[A-Za-z]{2}[0-9])[0-9]", re.ASCII
)
# A plus sign and a country code identify a phone number in any region.
_INTERNATIONAL_PHONE = re.compile(
    r"(?<![\w+])\+[1-9](?:(?:[ -]?(?:\(0\)|\([0-9]{1,4}\)|[0-9])){7,20}"
    r"|[0-9]{0,3}(?:\.[0-9]{1,4}){2,6})",
    re.ASCII,
)
_INTERNATIONAL_GROUP_END = re.compile(r"[0-9)](?=[ (-])", re.ASCII)
_INTERNATIONAL_DIGITS = range(10, 16)
_ASCII_DIGITS = frozenset("0123456789")
_DROP_DIGITS = dict.fromkeys(range(ord("0"), ord("9") + 1))


def _iban_body(length: int) -> re.Pattern[str]:
    blocks, tail = divmod(length - 4, 4)
    pattern = rf"(?:[ \t]?[A-Z0-9]{{4}}){{{blocks}}}"
    if tail:
        pattern += rf"[ \t]?[A-Z0-9]{{{tail}}}"
    return re.compile(pattern + r"(?![A-Z0-9])", _ASCII)


_IBAN_BODIES = {length: _iban_body(length) for length in set(_IBAN_LENGTHS.values())}


def valid_rrn_date(year: int, month: int, day: int, code: int) -> bool:
    century = 1900 if code in (1, 2, 5, 6) else 2000
    # Recently issued numbers can have randomized trailing digits.
    return 1 <= month <= 12 and 1 <= day <= calendar.monthrange(century + year, month)[1]


def valid_business_number(digits: str) -> bool:
    numbers = [int(digit) for digit in digits]
    weights = (1, 3, 7, 1, 3, 7, 1, 3, 5)
    total = sum(
        digit * weight for digit, weight in zip(numbers[:9], weights, strict=True)
    )
    total += (numbers[8] * 5) // 10
    return -total % 10 == numbers[9]


def _valid_labeled_bizno(value: str) -> bool:
    return valid_business_number(value.replace("-", ""))


def _valid_labeled_rrn(value: str) -> bool:
    digits = _SEPARATORS.sub("", value)
    return valid_rrn_date(
        int(digits[:2]), int(digits[2:4]), int(digits[4:6]), int(digits[6])
    )


def _valid_ssn(value: str) -> bool:
    digits = _SEPARATORS.sub("", value)
    return (
        0 < int(digits[:3]) < 900
        and digits[:3] != "666"
        and digits[3:5] != "00"
        and digits[5:] != "0000"
    )


def _valid_nino(value: str) -> bool:
    return value[:2].upper() not in {"BG", "GB", "NK", "KN", "TN", "NT", "ZZ"}


def _valid_spanish_id(value: str) -> bool:
    compact = _SEPARATORS.sub("", value).upper()
    number = compact[:-1].translate(str.maketrans("XYZ", "012"))
    return "TRWAGMYFPDXBNJZSQVHLCKE"[int(number) % 23] == compact[-1]


def _valid_nhs_number(value: str) -> bool:
    digits = _SEPARATORS.sub("", value)
    total = sum(
        int(digit) * weight
        for digit, weight in zip(digits[:9], range(10, 1, -1), strict=True)
    )
    return digits != "0000000000" and (11 - total % 11) % 11 == int(digits[-1])


def _luhn(digits: str) -> bool:
    total = 0
    for index, character in enumerate(reversed(digits)):
        digit = int(character)
        if index % 2:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _valid_sin(value: str) -> bool:
    digits = _SEPARATORS.sub("", value)
    return digits[0] != "0" and _luhn(digits)


_LABELED_IDS = {
    "BIZNO": (
        "KR",
        re.compile(r"[0-9]{3}-?[0-9]{2}-?[0-9]{5}"),
        _valid_labeled_bizno,
    ),
    "RRN": (
        "KR",
        re.compile(r"[0-9]{6}[ \t]?-?[ \t]?[1-8][0-9]{6}"),
        _valid_labeled_rrn,
    ),
    "US_SSN": (
        "US",
        re.compile(r"[0-9]{3}[- \t]?[0-9]{2}[- \t]?[0-9]{4}"),
        _valid_ssn,
    ),
    "UK_NINO": ("UK", _NINO, _valid_nino),
    "UK_NHS_NUMBER": (
        "UK",
        re.compile(r"[0-9]{3}[- \t]?[0-9]{3}[- \t]?[0-9]{4}"),
        _valid_nhs_number,
    ),
    "CA_SIN": (
        "CA",
        re.compile(r"[0-9]{3}(?:[- \t]?[0-9]{3}){2}"),
        _valid_sin,
    ),
    "AU_TFN": (
        "AU",
        re.compile(r"[0-9]{2,3}(?:[- \t]?[0-9]{3}){2}"),
        None,
    ),
    "IE_PPSN": (
        "EU",
        re.compile(r"[0-9]{7}(?:[A-Z]{1,2}|[ \t](?-i:[A-Z]{1,2}))", _ASCII),
        None,
    ),
    "ES_DNI": ("EU", _DNI, _valid_spanish_id),
    "ES_NIE": ("EU", _NIE, _valid_spanish_id),
}

_REGIONAL_RULES = (
    (("US",), "US_SSN", _SSN, _valid_ssn),
    (("UK",), "UK_NINO", _NINO, _valid_nino),
    (("EU",), "ES_DNI", _DNI, _valid_spanish_id),
    (("EU",), "ES_NIE", _NIE, _valid_spanish_id),
    (("US", "CA"), "PHONE", _NANP, None),
    (("UK",), "PHONE", _UK_PHONE, None),
    (("AU",), "PHONE", _AU_PHONE, None),
    (("EU",), "PHONE", _EU_PHONE, None),
    (("UK",), "POSTCODE", _UK_POSTCODE, None),
    (("CA",), "POSTCODE", _CA_POSTCODE, None),
)

REGIONAL_KINDS = frozenset(_LABELED_IDS) | {"PHONE", "POSTCODE", "IBAN", "IP", "MAC"}
# An identifier can start a longer value, such as "900101-1234567 (본인)".
_LABELED_ID_END = r"(?![0-9A-Za-z_]|[-.][0-9A-Za-z])"
_LABELED_ID_STARTS = {
    kind: re.compile(f"(?:{pattern.pattern}){_LABELED_ID_END}", pattern.flags)
    for kind, (_, pattern, _) in _LABELED_IDS.items()
}


def labeled_id_length(kind: str, value: str) -> int:
    """Return the length of the labeled value to veil, or 0 for an invalid ID."""
    # A field label names the identifier, so its format applies in any region.
    rule = _LABELED_IDS.get(kind)
    if rule is None:
        return len(value)
    match = _LABELED_ID_STARTS[kind].match(value)
    if match is None or (rule[2] is not None and not rule[2](match[0])):
        return 0
    return match.end()


def _iban_matches(text: str) -> Iterator[tuple[int, int, str]]:
    for match in _IBAN_CHECK.finditer(text):
        start = match.start() - 2
        length = _IBAN_LENGTHS.get(text[start : start + 2].upper())
        if length is None:
            continue
        body = _IBAN_BODIES[length].match(text, match.end())
        if body is None:
            continue
        value = _SEPARATORS.sub("", text[start : body.end()]).upper()
        digits = "".join(
            str(ord(char) - 55) if "A" <= char <= "Z" else char
            for char in value[4:] + value[:4]
        )
        if int(digits) % 97 == 1:
            yield start, body.end(), "IBAN"


def _mac_matches(text: str) -> Iterator[tuple[int, int]]:
    # A MAC never follows a separator, so its first separator starts a hint.
    starts = sorted(
        hint.start() - 2
        for separator, pattern in _MAC_HINTS
        if separator in text
        for hint in pattern.finditer(text)
    )
    end = 0
    for start in starts:
        if start < end or (match := _MAC.match(text, start)) is None:
            continue
        end = match.end()
        yield match.span()


def _international_end(text: str, start: int, end: int) -> int | None:
    # Without a regional format, end at the longest digit group that keeps
    # 10 to 15 digits. Prefer an end that is not followed by ",digit", which
    # can be a decimal comma, but accept it when no other group fits.
    fallback = None
    for stop in _international_stops(text, start, end):
        value = text[start:stop]
        digits = len(value) - len(value.translate(_DROP_DIGITS)) - value.count("(0)")
        if digits not in _INTERNATIONAL_DIGITS:
            continue
        following, digit = text[stop : stop + 1], text[stop + 1 : stop + 2]
        if following in _ASCII_DIGITS or (following == "." and digit in _ASCII_DIGITS):
            continue
        if following == "," and digit in _ASCII_DIGITS:
            fallback = fallback or stop
            continue
        return stop
    return fallback


def _international_stops(text: str, start: int, end: int) -> Iterator[int]:
    yield end
    stops = [hit.end() for hit in _INTERNATIONAL_GROUP_END.finditer(text, start, end)]
    yield from reversed(stops)


def international_phones(text: str) -> Iterator[tuple[int, int]]:
    """Find numbers with a country code that a regional rule did not delimit."""
    if "+" not in text:
        return
    for match in _INTERNATIONAL_PHONE.finditer(text):
        start = match.start()
        stop = _international_end(text, start, match.end())
        if stop is not None:
            yield start, stop


def regional_matches(
    text: str,
    regions: tuple[str, ...],
    kinds: frozenset[str] | None,
    *,
    has_ascii_digit: bool = True,
) -> Iterator[tuple[int, int, str]]:
    if kinds is None or "MAC" in kinds:
        for start, end in _mac_matches(text):
            yield start, end, "MAC"
    # Every other identifier here contains an ASCII digit.
    if not has_ascii_digit:
        return
    if kinds is None or "IBAN" in kinds:
        yield from _iban_matches(text)

    for enabled, kind, pattern, validate in _REGIONAL_RULES:
        if (kinds is None or kind in kinds) and any(
            region in regions for region in enabled
        ):
            for match in pattern.finditer(text):
                if validate is None or validate(match[0]):
                    yield *match.span(), kind
