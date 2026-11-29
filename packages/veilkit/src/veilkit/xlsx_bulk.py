"""Compatibility imports for the bulk XLSX adapter."""

from .documents.xlsx_bulk import PseudonymizedFile, pseudonymize, restore, unveil, veil

__all__ = ["PseudonymizedFile", "pseudonymize", "restore", "unveil", "veil"]
