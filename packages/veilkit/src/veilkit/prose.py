"""Precision-first grammar repair around exact restored values in prose."""

import re
from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from os import PathLike, getpid
from pathlib import Path
from threading import Lock
from typing import Literal
from unicodedata import category, normalize

from ._keyset_store import KeysetStore
from ._text import RestoredSpan, RestoredText, restore_with_spans

_WINDOW = 28
_MAX_VALUE = 96
_DICTIONARY_LIMIT = 8 * 1024 * 1024
_DOCUMENT_MARKUP = re.compile(r"[`<>{}\[\]$\\]|~{3,}")
_LINE_SYNTAX = re.compile(
    r"[@:/\\|_=+%#*\[\]\t¬±×÷⁄\u2061-\u2064\u2190-\u22ff\u27c0-\u27ef\u2980-\u2aff]"
    r"|^(?: {4}| *(?:[-+*]|\d+[.)]) )|(?<=\w)[(（]|[-·] +"
)
_HANGUL_WORDS = re.compile(r"[가-힣]+(?: [가-힣]+)*")
_VALUE = re.compile(r"[^\W_]+(?:[ -][^\W_]+)*")
_ARTICLE = re.compile(r"(an|An|a|A) {1,8}\Z")
_PREVIOUS_WORD = re.compile(r"([A-Za-z]+) *\Z")
_ABBREVIATION = re.compile(
    r"adm|asst|capt|cmdr|col|corp|dept|dr|etc|fig|gen|gov|hon|inc|jr|lt|maj|mrs|mr|ms|"
    r"prof|rep|rev|sen|sgt|sr|st|supt|vs",
    re.IGNORECASE,
)
_LITERAL_QUOTE = re.compile(
    r"\b(?:choose|code|enter|exactly|filename|identifier|input|label|literal|paste|"
    r"password|query|save|search|select|set|submit|type|use|verbatim)\b"
    r"|비밀번호|암호|식별자|검색어|리터럴|코드|입력값|파일명",
    re.IGNORECASE,
)
_ROAD_CONTEXT = re.compile(r"주소|도로명|소재지|번지|우편번호")
_DIRECTIONAL_CUE = re.compile(
    r" +(?:(?:이동|출발)(?:했다가|했다|한다|합니다|하여|하고|하는|할)"
    r"|향하다|향했다|향한다|향하여|향하고|옮기다|옮겼다|갔다|간다|갑니다|가다|왔다)"
)
_CMU_WORD = re.compile(rb"([a-z]+)(?:\([0-9]+\))?")
_CMU_VOWELS = frozenset(b"AA AE AH AO AW AY EH ER EY IH IY OW OY UH UW".split())
_CMU_CONSONANTS = frozenset(
    b"B CH D DH F G HH JH K L M N NG P R S SH T TH V W Y Z ZH".split()
)
_LABELS = frozenset(
    [
        "plan",
        "grade",
        "vitamin",
        "part",
        "appendix",
        "section",
        "class",
        "group",
        "type",
        "model",
        "formula",
        "figure",
        "table",
        "attachment",
        "option",
        "item",
        "test",
        "case",
        "series",
        "phase",
        "zone",
        "category",
        "version",
        "chapter",
        "schedule",
        "level",
        "step",
        "sample",
        "panel",
        "status",
        "size",
        "batch",
        "revision",
        "code",
    ]
)
_OPEN_QUOTES = "\"'“‘«「『"
_CLOSE_QUOTES = "\"'”’»」』"
_QUOTE_START = re.compile(r"(?<!\w)[\"']|[“‘«「『]")
_QUOTE_ENDS = dict(zip(_OPEN_QUOTES, _CLOSE_QUOTES, strict=True))
_LINE_BREAKS = "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"
_LINE_BREAK = re.compile(rf"[{_LINE_BREAKS}]")
_QUOTE_OR_BREAK = re.compile(rf"[{_OPEN_QUOTES}{_CLOSE_QUOTES}{_LINE_BREAKS}]")
_SENTENCE_END = ".!?。！？"
_CLAUSE_END = _SENTENCE_END + "…;；"
_PUNCTUATION = ",.!?。，！？…;；" + _CLOSE_QUOTES + ")）"
_JOINERS = "./\\−"
_PARTICLE_FAMILIES = (
    (("으로", "로"), "JKB"),
    (("은", "는"), "JX"),
    (("이", "가"), "JKS"),
    (("을", "를"), "JKO"),
    (("과", "와"), "JC"),
)
_PARTICLES = {
    surface: (forms, tag, "제주" if index else "부산")
    for forms, tag in _PARTICLE_FAMILIES
    for index, surface in enumerate(forms)
}
_SUPPLEMENTS = ("부터", "도", "만")
_KIWI_LOCK = Lock()
_KIWI_PID: int | None = None


@dataclass(frozen=True, slots=True)
class _Patch:
    start: int
    end: int
    old: str
    new: str


@lru_cache(maxsize=1)
def _kiwi():
    try:
        from kiwipiepy import Kiwi
    except ImportError:
        raise ImportError(
            "Install kiwipiepy separately for Korean grammar repair"
        ) from None
    return Kiwi(num_workers=1, integrate_allomorph=False, model_type="cong")


def _tokenize(window: str):
    global _KIWI_PID
    pid = getpid()
    if _KIWI_PID is not None and _KIWI_PID != pid:
        return ()
    _KIWI_PID = pid
    with _KIWI_LOCK:
        return _kiwi().tokenize(window)


def _cmu_onsets(path: str | PathLike[str]) -> dict[str, bool | None]:
    remaining = _DICTIONARY_LIMIT
    onsets: dict[str, bool | None] = {}
    with Path(path).open("rb") as source:
        while line := source.readline(remaining + 1):
            remaining -= len(line)
            if remaining < 0:
                raise ValueError("Pronunciation dictionary exceeds the 8 MiB limit")
            fields = line.lower().split(maxsplit=2)
            if len(fields) < 2 or (word := _CMU_WORD.fullmatch(fields[0])) is None:
                continue
            phone = fields[1].upper()
            if phone[-1:] in (b"0", b"1", b"2") and phone[:-1] in _CMU_VOWELS:
                vowel = True
            elif phone in _CMU_CONSONANTS:
                vowel = False
            else:
                vowel = None
            name = word[1].decode("ascii")
            if onsets.setdefault(name, vowel) != vowel:
                onsets[name] = None
    return onsets


def _word_char(char: str) -> bool:
    kind = category(char)
    return char.isalnum() or kind == "Pc" or kind.startswith("M")


def _has_ambiguous_quotes(text: str) -> bool:
    opening = _QUOTE_START.search(text)
    if opening is None or not _LINE_BREAK.search(text):
        return False
    # A cue can describe a quoted value on another line or Markdown span.
    if _LITERAL_QUOTE.search(text):
        return True
    closing = None
    for marker in _QUOTE_OR_BREAK.finditer(text, opening.start()):
        char = marker[0]
        index = marker.start()
        if char in _LINE_BREAKS:
            if closing is not None:
                return True
        elif char == closing:
            closing = None
        elif _QUOTE_START.match(text, index):
            # A single-quote closer can also be a possessive at a line wrap.
            if char in "'‘":
                return True
            if closing is None:
                closing = _QUOTE_ENDS[char]
    return False


def _right_boundary(text: str, position: int, limit: int) -> bool:
    if position == limit or text[position].isspace():
        return True
    if text[position] not in _PUNCTUATION:
        return False
    return position + 1 == limit or not _word_char(text[position + 1])


def _window_left(text: str, start: int, lower: int) -> int:
    bound = max(lower, start - _WINDOW)
    for index in range(start - 1, bound - 1, -1):
        if text[index] in _CLAUSE_END:
            return index + 1
    return bound


def _window_right(text: str, end: int, upper: int) -> int:
    bound = min(upper, end + _WINDOW)
    for index in range(end, bound):
        if text[index] in _CLAUSE_END:
            return index + 1
    return bound


def _particle_form(reading: str, forms: tuple[str, str]) -> str | None:
    if not reading:
        return None
    last = ord(reading[-1])
    if not 0xAC00 <= last <= 0xD7A3:
        return None
    coda = (last - 0xAC00) % 28
    return forms[coda == 0 or (forms == ("으로", "로") and coda == 8)]


def _matches_token(token, form: str, tag: str, start: int) -> bool:
    return (token.form, token.tag, token.start, token.len) == (
        form,
        tag,
        start,
        len(form),
    )


def _korean_patch(
    text: str, span: RestoredSpan, reading: str, lower: int, upper: int, line_end: int
) -> _Patch | None:
    if span.start > 0 and not (
        text[span.start - 1].isspace() or text[span.start - 1] in _OPEN_QUOTES
    ):
        return None
    for surface, (forms, tag, proxy) in _PARTICLES.items():
        stop = span.end + len(surface)
        if stop <= upper and text.startswith(surface, span.end):
            break
    else:
        return None
    selected = _particle_form(reading, forms)
    if selected is None or selected == surface:
        return None
    supplement = ""
    if not _right_boundary(text, stop, line_end):
        for suffix in _SUPPLEMENTS:
            limit = stop + len(suffix)
            if (
                limit <= upper
                and text.startswith(suffix, stop)
                and _right_boundary(text, limit, line_end)
            ):
                supplement = suffix
                break
        else:
            return None

    left = text[_window_left(text, span.start, lower) : span.start]
    right = text[span.end : _window_right(text, span.end, upper)]
    if surface == "로":
        cue = _DIRECTIONAL_CUE.match(right, len(surface) + len(supplement))
        if (
            _ROAD_CONTEXT.search(left)
            or cue is None
            or not _right_boundary(text, span.end + cue.end(), line_end)
        ):
            return None
    tokens = _tokenize(left + proxy + right)
    proxy_start = len(left)
    particle_start = proxy_start + len(proxy)
    for index, token in enumerate(tokens):
        if not _matches_token(token, proxy, "NNP", proxy_start):
            continue
        if index and tokens[index - 1].start + tokens[index - 1].len > proxy_start:
            return None
        position = index + 1
        if position >= len(tokens) or not _matches_token(
            tokens[position], surface, tag, particle_start
        ):
            return None
        next_position = position + 1
        if supplement:
            if next_position >= len(tokens) or not _matches_token(
                tokens[next_position], supplement, "JX", particle_start + len(surface)
            ):
                return None
            next_position += 1
        if next_position < len(tokens) and tokens[
            next_position
        ].start < particle_start + len(surface) + len(supplement):
            return None
        return _Patch(span.end, stop, surface, selected)
    return None


def _sentence_start(text: str, lower: int, start: int) -> bool:
    preceding = text[max(lower, start - _WINDOW) : start].rstrip(" ")
    if not preceding:
        return start - lower <= _WINDOW
    last = preceding[-1]
    if last in _OPEN_QUOTES:
        return (
            len(preceding) == 1
            or preceding[-2].isspace()
            or preceding[-2] in _SENTENCE_END
        )
    if last == ".":
        word = _PREVIOUS_WORD.search(preceding[:-1])
        if word and (len(word[1]) <= 2 or _ABBREVIATION.fullmatch(word[1])):
            return False
    return last in _SENTENCE_END


def _english_patch(
    text: str, span: RestoredSpan, vowel: bool, lower: int, upper: int
) -> _Patch | None:
    if not _right_boundary(text, span.end, upper):
        return None
    window_start = _window_left(text, span.start, lower)
    match = _ARTICLE.search(text, window_start, span.start)
    if match is None:
        return None
    start, end = match.span(1)
    if start:
        preceding = text[start - 1]
        if (
            _word_char(preceding)
            or preceding in _JOINERS
            or category(preceding) == "Pd"
        ):
            return None
        if preceding in _OPEN_QUOTES and start > 1 and _word_char(text[start - 2]):
            return None
    prefix = text[max(lower, start - _WINDOW) : start].rstrip(" ")
    if (
        prefix
        and prefix[-1] in _OPEN_QUOTES
        and (span.end == upper or text[span.end] in _CLOSE_QUOTES)
    ):
        return None
    previous = _PREVIOUS_WORD.search(prefix.rstrip(" (（-–—" + _OPEN_QUOTES))
    if previous and previous[1].lower() in _LABELS:
        return None
    current = match[1]
    selected = "an" if vowel else "a"
    if current[0].isupper():
        if not _sentence_start(text, lower, start):
            return None
        selected = selected.capitalize()
    return _Patch(start, end, current, selected) if current != selected else None


def _safe_patches(
    text: str, spans: tuple[RestoredSpan, ...], patches: list[_Patch]
) -> str:
    restored = [span for span in spans if span.start < span.end]
    ends = [span.end for span in restored]
    patches.sort(key=lambda patch: (patch.start, patch.end))
    safe = []
    index = 0
    while index < len(patches):
        patch = patches[index]
        stop = patch.end
        following = index + 1
        while following < len(patches) and patches[following].start < stop:
            stop = max(stop, patches[following].end)
            following += 1
        if following == index + 1 and (
            0 <= patch.start < patch.end <= len(text)
            and text[patch.start : patch.end] == patch.old
        ):
            next_span = bisect_right(ends, patch.start)
            if next_span == len(restored) or restored[next_span].start >= patch.end:
                safe.append(patch)
        index = following
    if not safe:
        return text

    parts = []
    cursor = len(text)
    for patch in reversed(safe):
        parts.extend((text[patch.end : cursor], patch.new))
        cursor = patch.start
    parts.append(text[:cursor])
    return "".join(reversed(parts))


class ProsePolisher:
    """Repair nearby grammar in explicitly opted-in, rewritten prose."""

    def __init__(
        self,
        language: Literal["ko", "en", "ko+en"],
        *,
        korean_readings: Mapping[str, str] | None = None,
        english_vowel_sounds: Mapping[str, bool] | None = None,
        cmudict_path: str | PathLike[str] | None = None,
    ) -> None:
        if language not in ("ko", "en", "ko+en"):
            raise ValueError("Prose language must be ko, en, or ko+en")
        self._korean = language in ("ko", "ko+en")
        self._english = language in ("en", "ko+en")
        self._readings = {
            original: normalize("NFC", reading)
            for original, reading in (korean_readings or {}).items()
        }
        self._vowels = dict(english_vowel_sounds or {})
        self._cmu = _cmu_onsets(cmudict_path) if cmudict_path is not None else {}

    def restore(self, text: str, keyset_id: str, store: KeysetStore) -> str:
        """Restore exact values, then repair qualified plain-prose neighbors."""
        return self._polish(restore_with_spans(text, keyset_id, store))

    def _polish(self, exact: RestoredText) -> str:
        text = exact.text
        spans = tuple(span for span in exact.spans if span.start < span.end)
        if not spans or _DOCUMENT_MARKUP.search(text) or _has_ambiguous_quotes(text):
            return text
        offset = 0
        index = 0
        patches = []
        for raw_line in text.splitlines(keepends=True):
            next_line = offset + len(raw_line)
            if index == len(spans):
                break
            if spans[index].start >= next_line:
                offset = next_line
                continue
            line = raw_line.rstrip("\r\n")
            line_end = offset + len(line)
            eligible = (
                line.isprintable()
                and _LINE_SYNTAX.search(line) is None
                and not (_QUOTE_START.search(line) and _LITERAL_QUOTE.search(line))
            )
            while index < len(spans) and spans[index].start < next_line:
                span = spans[index]
                lower = max(offset, spans[index - 1].end) if index else offset
                index += 1
                upper = (
                    min(line_end, spans[index].start)
                    if index < len(spans)
                    else line_end
                )
                if (
                    not eligible
                    or not lower <= span.start < span.end <= upper
                    or len(span.original) > _MAX_VALUE
                    or not _VALUE.fullmatch(span.original)
                ):
                    continue
                if self._korean:
                    reading = self._readings.get(span.original)
                    if reading is None:
                        reading = normalize("NFC", span.original)
                    if _HANGUL_WORDS.fullmatch(reading):
                        patch = _korean_patch(
                            text, span, reading, lower, upper, line_end
                        )
                        if patch is not None:
                            patches.append(patch)
                if self._english:
                    vowel = self._vowels.get(span.original)
                    if (
                        vowel is None
                        and span.original.isascii()
                        and span.original.isalpha()
                        and not span.original.isupper()
                    ):
                        vowel = self._cmu.get(span.original.lower())
                    if type(vowel) is bool:
                        patch = _english_patch(text, span, vowel, offset, line_end)
                        if patch is not None:
                            patches.append(patch)
            offset = next_line
        return _safe_patches(text, spans, patches)
