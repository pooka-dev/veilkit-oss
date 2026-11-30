"""Compatibility imports for the DOCX adapter."""

from .documents.docx import (
    PseudonymizedFile,
    preview,
    pseudonymize,
    restore,
    unveil,
    veil,
)

__all__ = ["PseudonymizedFile", "preview", "pseudonymize", "restore", "unveil", "veil"]
