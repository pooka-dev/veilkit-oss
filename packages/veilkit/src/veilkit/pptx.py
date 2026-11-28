"""Compatibility imports for the PPTX adapter."""

from .documents.pptx import PseudonymizedFile, pseudonymize, restore, unveil, veil

__all__ = ["PseudonymizedFile", "pseudonymize", "restore", "unveil", "veil"]
