"""Structured identifier rules selected by region."""

import re
from collections.abc import Iterator
from ipaddress import IPv6Address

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
_IPV6 = re.compile(
    r"(?<![A-Za-z0-9_:])(?=[0-9A-F]{0,4}:)[0-9A-F:.]{2,45}"
    r"(?:%[A-Za-z0-9_.-]{1,64})?(?![A-Za-z0-9_:%]|\.[0-9])",
    _ASCII,
)
_IBAN_START = re.compile(r"(?<!\w)([A-Z]{2})[0-9]{2}", _ASCII)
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


def _iban_body(length: int) -> re.Pattern[str]:
    blocks, tail = divmod(length - 4, 4)
    pattern = rf"(?:[ \t]?[A-Z0-9]{{4}}){{{blocks}}}"
    if tail:
        pattern += rf"[ \t]?[A-Z0-9]{{{tail}}}"
    return re.compile(pattern + r"(?![A-Z0-9])", _ASCII)


_IBAN_BODIES = {length: _iban_body(length) for length in set(_IBAN_LENGTHS.values())}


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
        re.compile(r"[0-9]{7}[ \t]?[A-Z]{1,2}", _ASCII),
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


def valid_labeled_id(kind: str, value: str, regions: tuple[str, ...]) -> bool:
    rule = _LABELED_IDS.get(kind)
    if rule is None:
        return True
    region, pattern, validate = rule
    return (
        region in regions
        and pattern.fullmatch(value) is not None
        and (validate is None or validate(value))
    )


def _iban_matches(
    text: str, regions: tuple[str, ...]
) -> Iterator[tuple[int, int, str]]:
    for match in _IBAN_START.finditer(text):
        country = match[1].upper()
        length = _IBAN_LENGTHS.get(country)
        if length is None or ("UK" if country == "GB" else "EU") not in regions:
            continue
        body = _IBAN_BODIES[length].match(text, match.end())
        if body is None:
            continue
        value = _SEPARATORS.sub("", text[match.start() : body.end()]).upper()
        digits = "".join(
            str(ord(char) - 55) if "A" <= char <= "Z" else char
            for char in value[4:] + value[:4]
        )
        if int(digits) % 97 == 1:
            yield match.start(), body.end(), "IBAN"


def regional_matches(
    text: str, regions: tuple[str, ...], kinds: frozenset[str] | None
) -> Iterator[tuple[int, int, str]]:
    if kinds is None or "IP" in kinds:
        for match in _IPV6.finditer(text):
            value = match[0].rstrip(".")
            try:
                IPv6Address(value)
            except ValueError:
                continue
            yield match.start(), match.start() + len(value), "IP"
    if kinds is None or "MAC" in kinds:
        for match in _MAC.finditer(text):
            yield *match.span(), "MAC"
    if ("EU" in regions or "UK" in regions) and (kinds is None or "IBAN" in kinds):
        yield from _iban_matches(text, regions)

    for enabled, kind, pattern, validate in _REGIONAL_RULES:
        if (kinds is None or kind in kinds) and any(
            region in regions for region in enabled
        ):
            for match in pattern.finditer(text):
                if validate is None or validate(match[0]):
                    yield *match.span(), kind
