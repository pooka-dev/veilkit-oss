"""Compatibility imports for the DOCX adapter."""

from .documents.docx import PseudonymizedFile, pseudonymize, restore, unveil, veil

__all__ = ["PseudonymizedFile", "pseudonymize", "restore", "unveil", "veil"]
