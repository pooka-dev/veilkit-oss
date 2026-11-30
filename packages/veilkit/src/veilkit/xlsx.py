"""Compatibility imports for the XLSX adapter."""

from .documents.xlsx import (
    PseudonymizedFile,
    preview,
    pseudonymize,
    restore,
    unveil,
    veil,
)

__all__ = ["PseudonymizedFile", "preview", "pseudonymize", "restore", "unveil", "veil"]
