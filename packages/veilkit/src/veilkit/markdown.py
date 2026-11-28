"""Veil literal CommonMark prose with the optional Rust wheel."""

import re
from functools import partial

from . import _native_formats
from ._detection import DictionaryMatcher
from ._files import (
    EditText,
    PseudonymizedFile,
    apply_edits,
    unveil_file,
    veil_file,
)
from ._keyset_store import KeysetStore
from ._text import _Pseudonymizer, _trace_restoration
from .prose import ProsePolisher, _has_ambiguous_quotes

_LIMIT = 16 * 1024 * 1024
_MARKDOWN_TOKEN = re.compile(r"veilkit-([0-9a-f]{32})-([1-9][0-9]*)-token")
_AMBIGUOUS_PROSE = re.compile(
    r"[|$<\\{}]|\A[\ufeff \t\r\n]*(?:---|\+\+\+)[ \t]*(?:\r|\n|\Z)"
)


def _rewrite(
    data: bytes,
    edit: EditText,
    *,
    restore_tokens: bool = False,
    polisher: ProsePolisher | None = None,
) -> bytes:
    if len(data) > _LIMIT:
        raise ValueError("Markdown exceeds the 16 MiB input limit")
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Markdown must be valid UTF-8") from None

    def prose(text: str, line_alone: bool = False) -> str | None:
        if restore_tokens:
            edits = []
            for match in _MARKDOWN_TOKEN.finditer(text):
                known = edit(f"[[veilkit:{match[1]}:{match[2]}]]", False)
                if known:
                    edits.append((match.start(), match.end(), known[0][2]))
        else:
            edits = [
                (
                    start,
                    stop,
                    token.removeprefix("[[").removesuffix("]]").replace(":", "-")
                    + "-token",
                )
                for start, stop, token in edit(text, False)
            ]
        if not edits:
            return None
        if polisher is not None and line_alone:
            return polisher._polish(_trace_restoration(text, edits))
        return apply_edits(text, edits)

    native = _native_formats.load()
    if (
        polisher is None
        or _AMBIGUOUS_PROSE.search(source)
        or _has_ambiguous_quotes(source)
    ):
        output = native.rewrite_markdown(source, prose).encode("utf-8")
    else:
        output = native.rewrite_markdown(source, prose, classify_prose=True).encode(
            "utf-8"
        )
    if len(output) > _LIMIT:
        raise ValueError("Markdown exceeds the 16 MiB output limit")
    return output


def veil(
    data: bytes,
    store: KeysetStore,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
) -> PseudonymizedFile:
    """Replace detected spans in literal prose without rewriting markup."""
    veiler = _Pseudonymizer(dictionary=dictionary, nouns=nouns, numbers=numbers)
    return veil_file(store, partial(_rewrite, data), veiler)


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetStore,
    *,
    polisher: ProsePolisher | None = None,
) -> bytes:
    """Restore known tokens in literal prose with optional adjacent grammar repair."""
    return unveil_file(
        keyset_id,
        store,
        partial(_rewrite, data, restore_tokens=True, polisher=polisher),
    )


pseudonymize = veil
restore = unveil
