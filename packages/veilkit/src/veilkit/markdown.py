"""Compatibility imports for the Markdown adapter."""

from .documents.markdown import PseudonymizedFile, pseudonymize, restore, unveil, veil

__all__ = ["PseudonymizedFile", "pseudonymize", "restore", "unveil", "veil"]
