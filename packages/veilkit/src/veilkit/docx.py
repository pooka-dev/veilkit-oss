"""Short import path for the DOCX adapter."""

from .documents.docx import (
    VeiledFile,
    preview,
    redact,
    unveil,
    veil,
)

__all__ = ["VeiledFile", "preview", "redact", "unveil", "veil"]
