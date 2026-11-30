"""Expose OCR matches in the coordinate system of the normalized image."""

from .._detection import Detector, DictionaryMatcher
from .._policy import DetectionPolicy
from ..ocr import Match, Recognizer, _matches
from ._pixels import _png
from .parsing import Region, parse


def preview_ocr(
    data: bytes,
    *,
    recognizer: Recognizer,
    padding: int = 2,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
    detector: Detector | None = None,
) -> tuple[Match[Region], ...]:
    """Find candidate regions for review before applying an image mask."""
    with parse(data) as pixels:
        return tuple(
            _matches(
                _png(pixels),
                pixels.size,
                recognizer,
                Region,
                padding=padding,
                dictionary=dictionary,
                nouns=nouns,
                numbers=numbers,
                policy=policy,
                detector=detector,
            )
        )
