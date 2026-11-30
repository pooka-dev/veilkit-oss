"""Compatibility imports for the HWPX adapter."""

from .documents.hwpx import (
    PseudonymizedFile,
    preview,
    pseudonymize,
    restore,
    unveil,
    veil,
)

__all__ = ["PseudonymizedFile", "preview", "pseudonymize", "restore", "unveil", "veil"]
