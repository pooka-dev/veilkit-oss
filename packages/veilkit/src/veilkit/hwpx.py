"""Compatibility imports for the HWPX adapter."""

from .documents.hwpx import PseudonymizedFile, pseudonymize, restore, unveil, veil

__all__ = ["PseudonymizedFile", "pseudonymize", "restore", "unveil", "veil"]
