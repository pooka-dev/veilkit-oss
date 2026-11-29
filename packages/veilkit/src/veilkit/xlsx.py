"""Compatibility imports for the XLSX adapter."""

from .documents.xlsx import PseudonymizedFile, pseudonymize, restore, unveil, veil

__all__ = ["PseudonymizedFile", "pseudonymize", "restore", "unveil", "veil"]
