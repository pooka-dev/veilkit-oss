"""Map recognized words to reviewable regions using Veilkit's text detector."""

import re
import subprocess
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import groupby
from math import isfinite
from typing import Generic, Protocol, TypeVar

from ._detection import Detector, DictionaryMatcher, _validate_options, detect
from ._policy import DetectionPolicy, _check_policy

__all__ = ["Match", "OCRError", "Recognizer", "Tesseract", "Word"]

_Box = tuple[int, int, int, int]
_Region = TypeVar("_Region")
_MAX_CHARACTERS = 2_000_000
_MAX_WORDS = 100_000
_LANGUAGES = re.compile(r"[a-zA-Z0-9_]+(?:\+[a-zA-Z0-9_]+)*")
_TSV_HEADER = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num"
    "\tleft\ttop\twidth\theight\tconf\ttext"
)
_LANGUAGE_ERRORS = (b"Error opening data file", b"Failed loading language")


class OCRError(RuntimeError):
    """Recognition failed before a candidate list could be produced."""


@dataclass(frozen=True, slots=True)
class Word:
    """Recognized text and half-open display pixel bounds on a numbered line."""

    text: str = field(repr=False)
    bounds: _Box
    line: int
    confidence: float | None = None


@dataclass(frozen=True, slots=True)
class Match(Generic[_Region]):
    """A detected type and candidate region, without the recognized text."""

    kind: str
    region: _Region
    confidence: float | None


class Recognizer(Protocol):
    """Recognize one orientation-corrected PNG in reading order."""

    def __call__(self, png: bytes, /) -> Iterable[Word]: ...


def _tsv_words(raw: bytes) -> Iterator[Word]:
    try:
        lines = raw.decode("utf-8").splitlines()
        if not lines or lines[0] != _TSV_HEADER:
            raise ValueError
        line_number = 0
        current_line = None
        for row in lines[1:]:
            fields = row.split("\t", 11)
            if len(fields) != 12:
                raise ValueError
            if fields[0] != "5" or not (text := fields[11].strip()):
                continue
            key = fields[1:5]
            if key != current_line:
                line_number += 1
                current_line = key
            left, top, width, height = map(int, fields[6:10])
            yield Word(
                text,
                (left, top, left + width, top + height),
                line_number,
                float(fields[10]) / 100,
            )
    except ValueError:
        raise OCRError("Tesseract returned invalid recognition data") from None


@dataclass(frozen=True, slots=True)
class Tesseract:
    """Recognize locally with the Tesseract command and installed language data."""

    languages: str = "eng"
    timeout: float = 15
    page_segmentation: int = 3

    def __post_init__(self) -> None:
        if not isinstance(self.languages, str) or not _LANGUAGES.fullmatch(
            self.languages
        ):
            raise ValueError("Use Tesseract language codes such as 'eng' or 'eng+kor'")
        if type(self.timeout) not in (int, float) or not 0 < self.timeout <= 300:
            raise ValueError(
                "OCR timeout must be greater than 0 and at most 300 seconds"
            )
        if type(self.page_segmentation) is not int or self.page_segmentation not in {
            1,
            3,
            4,
            5,
            6,
            7,
            8,
            9,
            10,
            11,
            12,
            13,
        }:
            raise ValueError(
                "Select a Tesseract page segmentation mode that recognizes text"
            )

    def __call__(self, png: bytes, /) -> Iterable[Word]:
        try:
            result = subprocess.run(
                [
                    "tesseract",
                    "stdin",
                    "stdout",
                    "-l",
                    self.languages,
                    "--psm",
                    str(self.page_segmentation),
                    "-c",
                    "tessedit_create_tsv=1",
                ],
                input=png,
                capture_output=True,
                timeout=self.timeout,
                check=True,
            )
        except FileNotFoundError:
            raise OCRError(
                "Install the Tesseract command and its language data"
            ) from None
        except subprocess.TimeoutExpired:
            raise OCRError("Tesseract recognition timed out") from None
        except (OSError, subprocess.CalledProcessError):
            raise OCRError(
                "Tesseract could not recognize the page; check its language data"
            ) from None
        if any(message in result.stderr for message in _LANGUAGE_ERRORS):
            raise OCRError("Tesseract could not load all requested language data")
        return _tsv_words(result.stdout)


def _checked_words(words: Iterable[Word], size: tuple[int, int]) -> Iterator[Word]:
    width, height = size
    last_line = -1
    characters = 0
    for number, word in enumerate(words):
        if number >= _MAX_WORDS or characters >= _MAX_CHARACTERS:
            raise OCRError("OCR output exceeds the page text limit")
        if not isinstance(word, Word):
            raise OCRError("OCR recognizer must return Word values")
        text, bounds, line, confidence = (
            word.text,
            word.bounds,
            word.line,
            word.confidence,
        )
        if (
            not isinstance(text, str)
            or not text.strip()
            or "\r" in text
            or "\n" in text
            or "\x00" in text
            or type(line) is not int
            or line < max(last_line, 0)
        ):
            raise OCRError("OCR returned invalid text or reading order")
        characters += len(text)
        if characters > _MAX_CHARACTERS:
            raise OCRError("OCR output exceeds the page text limit")
        if (
            not isinstance(bounds, tuple)
            or len(bounds) != 4
            or any(type(v) is not int for v in bounds)
        ):
            raise OCRError("OCR returned invalid pixel coordinates")
        left, top, right, bottom = bounds
        if not (0 <= left < right <= width and 0 <= top < bottom <= height):
            raise OCRError("OCR coordinates extend outside the image")
        if confidence is not None and (
            type(confidence) not in (int, float)
            or not 0 <= confidence <= 1
            or not isfinite(confidence)
        ):
            raise OCRError("OCR confidence must be between 0 and 1")
        last_line = line
        yield word


def _matches(
    png: bytes,
    size: tuple[int, int],
    recognizer: Recognizer,
    region: Callable[[int, int, int, int], _Region],
    *,
    padding: int,
    dictionary: DictionaryMatcher | None,
    nouns: bool,
    numbers: bool,
    policy: DetectionPolicy | None,
    detector: Detector | None,
) -> Iterator[Match[_Region]]:
    _validate_options(nouns, numbers)
    _check_policy(policy)
    if type(padding) is not int or padding < 0:
        raise ValueError("OCR padding must be a nonnegative integer")
    words = _checked_words(recognizer(png), size)
    for _, line in groupby(words, key=lambda word: word.line):
        row = list(line)
        starts, ends = [], []
        offset = 0
        for word in row:
            starts.append(offset)
            ends.append(offset + len(word.text))
            offset = ends[-1] + 1
        text = " ".join(word.text for word in row)
        for match in detect(
            text,
            dictionary=dictionary,
            nouns=nouns,
            numbers=numbers,
            policy=policy,
            detector=detector,
        ):
            selected = row[
                bisect_right(ends, match.start) : bisect_left(starts, match.end)
            ]
            if not selected:
                continue
            bounds = region(
                max(0, min(word.bounds[0] for word in selected) - padding),
                max(0, min(word.bounds[1] for word in selected) - padding),
                min(size[0], max(word.bounds[2] for word in selected) + padding),
                min(size[1], max(word.bounds[3] for word in selected) + padding),
            )
            confidence = [word.confidence for word in selected]
            score = None if None in confidence else min(confidence)
            yield Match(match.kind, bounds, score)
