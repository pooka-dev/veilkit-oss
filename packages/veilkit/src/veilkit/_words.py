"""Optional word masking for Korean and English."""

import re
from collections.abc import Iterator

from ._korean import tokenize as _tokenize_korean

_LATIN_RANGES = (
    (0x0041, 0x005A),
    (0x0061, 0x007A),
    (0x00C0, 0x00D6),
    (0x00D8, 0x00F6),
    (0x00F8, 0x024F),
    (0x1E00, 0x1EFF),
    (0x2C60, 0x2C7F),
    (0xA720, 0xA7FF),
    (0xAB30, 0xAB6F),
    (0xFF21, 0xFF3A),
    (0xFF41, 0xFF5A),
)
_LATIN = "".join(rf"\u{first:04x}-\u{last:04x}" for first, last in _LATIN_RANGES)
_LATIN_CAPITALS = "".join(
    chr(letter)
    for first, last in _LATIN_RANGES
    for letter in range(first, last + 1)
    if chr(letter).istitle()
)
_LATIN_LETTER = rf"[{_LATIN}][\u0300-\u036f]*"
_LATIN_WORD = rf"(?:{_LATIN_LETTER})+(?:['’](?:{_LATIN_LETTER})+)*"
_HANGUL = (
    r"[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7a3\ud7b0-\ud7ff\uffa0-\uffdc]+"
)
_WORD_PATTERNS = {"en": re.compile(_LATIN_WORD), "ko": re.compile(_HANGUL)}
_EN_TOKENS = re.compile(rf"{_LATIN_WORD}|{_HANGUL}|\d+(?:\.\d+)?|[^\s]")
_CAPITALIZED = (
    rf"[{_LATIN_CAPITALS}][\u0300-\u036f]*(?:{_LATIN_LETTER})*"
    rf"(?:[-'’](?:{_LATIN_LETTER})+)*"
)
_NAME_PART = rf"(?:[{_LATIN_CAPITALS}]\.|{_CAPITALIZED})"
_NAME_PARTICLE = r"(?i:al|bin|da|de|del|della|den|der|di|du|la|le|van|von)"
_EN_NAME = re.compile(
    r"\b(?i:(?:mr|mrs|ms|miss|mx|dr|prof)\.?|my name is|signed by|contact person is)[ \t]+"
    rf"({_NAME_PART}(?:[ \t]+(?:{_NAME_PARTICLE}[ \t]+){{0,2}}{_NAME_PART}){{0,7}})"
    rf"(?![{_LATIN}'’-])"
)
_KO_NAME = re.compile(
    r"(?<![가-힣])([가-힣]{2,4})[ \t]+(?:님|씨)(?=[^가-힣]|[이가은는을를께의와과도]|$)"
    r"|이름은[ \t]+([가-힣]{2,4}?)(?=입니다|이에요|예요|[^\w]|$)"
)
_NAMES = {"en": _EN_NAME, "ko": _KO_NAME}


def _english_tags(text: str) -> Iterator[tuple[int, int, str]]:
    try:
        from nltk import pos_tag
    except ImportError:
        raise ImportError("Install veilkit[en] for English noun masking") from None

    tokens = list(_EN_TOKENS.finditer(text))
    try:
        tags = pos_tag([token[0] for token in tokens], lang="eng")
    except LookupError:
        raise LookupError(
            "Install the NLTK averaged_perceptron_tagger_eng model for English noun masking"
        ) from None
    for token, (word, tag) in zip(tokens, tags, strict=True):
        if _WORD_PATTERNS["en"].fullmatch(word) is not None:
            yield *token.span(), tag


def word_matches(
    text: str, languages: tuple[str, ...], level: str, kinds: frozenset[str] | None
) -> Iterator[tuple[int, int, str]]:
    proper = kinds is None or "PROPER_NOUN" in kinds
    common = level == "high" and (kinds is None or "NOUN" in kinds)
    for language in languages:
        if kinds is None or "NAME" in kinds:
            for match in _NAMES[language].finditer(text):
                yield *match.span(match.lastindex), "NAME"

        words = _WORD_PATTERNS[language]
        if level == "xhigh" and (kinds is None or "WORD" in kinds):
            for match in words.finditer(text):
                yield *match.span(), "WORD"
        elif level in ("medium", "high") and (proper or common) and words.search(text):
            if language == "en":
                for start, end, tag in _english_tags(text):
                    if proper and tag in ("NNP", "NNPS"):
                        yield start, end, "PROPER_NOUN"
                    elif common and tag in ("NN", "NNS"):
                        yield start, end, "NOUN"
            else:
                for token in _tokenize_korean(text):
                    start, end = token.start, token.start + token.len
                    if not words.search(text, start, end):
                        continue
                    if proper and token.tag == "NNP":
                        yield start, end, "PROPER_NOUN"
                    elif common and token.tag in ("NNG", "NNB"):
                        yield start, end, "NOUN"
