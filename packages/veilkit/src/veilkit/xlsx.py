"""Short import path for the XLSX adapter."""

from .documents.xlsx import (
    VeiledFile,
    preview,
    redact,
    unveil,
    veil,
)

__all__ = ["VeiledFile", "preview", "redact", "unveil", "veil"]
