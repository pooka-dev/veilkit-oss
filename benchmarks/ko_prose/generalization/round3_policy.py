"""Context guards for experimental PB filtering and PERSON recall rescue."""

import re
import unicodedata

from veilkit import PiiMatch

from .improved_rules import _COMPOUND, _PARTICLE, _PERSON, _TITLE

OPTIONS = ("r3-person", "r3-full")
RESCUE_MARGIN = 1.0

_BODY = r"[가-힣]{2,13}?(?:청|처|부|국|원|관|단|공단|위원회|연구소|센터|교육청)"
_PB_PREFIX = re.compile(
    r"(?<!\w)(?:공개[ \t]+기관명[ \t]*[:：=][ \t]*|"
    r"공공[ \t]*기관인[ \t]+|공개[ \t]+자료[ \t]+제공[ \t]+기관(?:은|는|이|가)[ \t]+)"
    rf"(?P<body>{_BODY})(?={_PARTICLE}(?!\w))"
)
_PB_SUFFIX = re.compile(
    rf"(?<!\w)(?P<body>{_BODY})(?:은|는|이|가)[ \t]+"
    r"(?:(?:명칭|기관명|이름)을[ \t]+)?공개(?:한|하는)[ \t]+공공[ \t]*기관(?=이다|이었|[ \t.,!?;:]|$)"
)
_COMPOUND_SURNAME = re.compile(_COMPOUND)
_GIVEN_NAME = re.compile(r"[ \t]?[가-힣]{1,2}")
_PARTICLE_ONLY = re.compile(_PARTICLE)
_PARTICLE_CONTINUATION = re.compile(rf"[ \t]+(?!{_TITLE}{_PARTICLE}(?!\w))(?=[가-힣])")
_PLACED = re.compile(r"(?<!\w)[가-힣0-9·-]{1,22}에서[ \t]+\Z")
_HUMAN_SUBJECT = re.compile(
    rf"(?P<value>{_PERSON})(?P<particle>[이가은는])[ \t]+"
    r"(?:검토|보고|서명|확인|수행|제출|진술|답변|기록|발표)"
    r"(?:했(?:다|고|으며)|하였(?:다|고|으며)|합니다)(?!\w)"
)


def public_body_ranges(text):
    return sorted(
        {
            match.span("body")
            for pattern in (_PB_PREFIX, _PB_SUFFIX)
            for match in pattern.finditer(text)
        }
    )


def compound_extension(text, match, proposal):
    stem = unicodedata.normalize("NFC", text[match.start : match.end])
    raw = text[match.end : proposal.end]
    addition = unicodedata.normalize("NFC", raw)
    if not (
        _COMPOUND_SURNAME.fullmatch(stem)
        and _GIVEN_NAME.fullmatch(addition)
        and not _PARTICLE_ONLY.fullmatch(addition.strip())
    ):
        return None
    given = addition.strip()
    if len(given) != 2 or not _PARTICLE_CONTINUATION.match(text, proposal.end):
        return proposal
    syllable, particle = given
    has_coda = (ord(syllable) - 0xAC00) % 28 != 0
    if particle not in ("이은을과" if has_coda else "가는를와"):
        return proposal
    for width in range(1, 4):
        if unicodedata.normalize("NFC", raw[-width:]) == particle:
            return PiiMatch(proposal.start, proposal.end - width, "NAME")
    return proposal


def secondary_people(text, seeds):
    for start, margin in seeds:
        if margin > RESCUE_MARGIN or not _PLACED.search(
            text[max(0, start - 32) : start]
        ):
            continue
        proposal = _HUMAN_SUBJECT.match(text, start)
        if proposal is None:
            continue
        consonant = (ord(proposal["value"][-1]) - 0xAC00) % 28 != 0
        if consonant == (proposal["particle"] in "이은"):
            yield PiiMatch(*proposal.span("value"), "NAME")
