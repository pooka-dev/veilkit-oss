"""Compatibility imports for the original text API and serialized result classes."""

from .masking import PseudonymizedText, veil
from .restoration import RestoredSpan, RestoredText, unveil, unveil_with_spans

pseudonymize = veil
restore = unveil
restore_with_spans = unveil_with_spans

__all__ = [
    "PseudonymizedText",
    "RestoredSpan",
    "RestoredText",
    "pseudonymize",
    "restore",
    "restore_with_spans",
    "unveil",
    "unveil_with_spans",
    "veil",
]
