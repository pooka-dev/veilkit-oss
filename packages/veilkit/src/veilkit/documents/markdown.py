"""Veil literal CommonMark prose with the optional Rust wheel."""

import re
from functools import partial
from string import punctuation
from unicodedata import category

from .. import _native_formats
from .._detection import Detector, DictionaryMatcher
from .._edits import EditText, apply_edits
from .._keyset_store import KeysetReader, KeysetWriter
from .._policy import DetectionPolicy, MaskMode, _whole_mode
from .._tokens import TokenMode
from ..masking import PseudonymizedFile, _Pseudonymizer, _veil_file
from ..prose import ProsePolisher, _has_ambiguous_quotes
from ..restoration import _trace_restoration, _unveil_file

_LIMIT = 16 * 1024 * 1024
_MARKDOWN_TOKEN = re.compile(r"veilkit-([0-9a-f]{32})-([1-9][0-9]*)-token")
_AMBIGUOUS_PROSE = re.compile(
    r"[|$<\\{}]|\A[\ufeff \t\r\n]*(?:---|\+\+\+)[ \t]*(?:\r|\n|\Z)"
)


def _markdown_token(token: str, token_mode: TokenMode) -> str:
    if token_mode == "length":
        return token
    return token.removeprefix("[[").removesuffix("]]").replace(":", "-") + "-token"


def _markup_edge(character: str) -> bool:
    return (
        character.isspace()
        or character in punctuation
        or category(character)[0] in {"P", "S"}
    )


def _prose_bounds(text: str) -> tuple[int, int]:
    start, end = 0, len(text)
    while start < end and _markup_edge(text[start]):
        start += 1
    while end > start and _markup_edge(text[end - 1]):
        end -= 1
    return start, end


def _veil_group(veiler: _Pseudonymizer, parts: list[str]) -> list[str] | None:
    spans = veiler.spans("".join(parts), False)
    if not spans:
        return None

    output = []
    index = offset = 0
    for part in parts:
        limit = offset + len(part)
        first, last = _prose_bounds(part) if len(parts) > 1 else (0, len(part))
        edits = []
        # Each styled span keeps its own value token to preserve emphasis delimiters.
        while index < len(spans) and spans[index][0] < limit:
            start, end = spans[index]
            left = max(first, start - offset)
            right = min(last, end - offset)
            original = part[left:right]
            value = original.strip()
            if value:
                left += len(original) - len(original.lstrip())
                edits.append(
                    (
                        left,
                        left + len(value),
                        _markdown_token(veiler.token(value), veiler.token_mode),
                    )
                )
            if end > limit:
                break
            index += 1
        output.append(apply_edits(part, edits))
        offset = limit
    return output


def _rewrite(
    data: bytes,
    edit: EditText,
    *,
    whole: bool = False,
    grouped_veiler: _Pseudonymizer | None = None,
    restore_tokens: bool = False,
    polisher: ProsePolisher | None = None,
    token_mode: TokenMode = "key",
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
            # Preserve the characters that determine whether emphasis markers open or close.
            left, right = _prose_bounds(text) if whole else (0, len(text))
            edits = [
                (left + start, left + stop, _markdown_token(token, token_mode))
                for start, stop, token in edit(text[left:right], whole)
            ]
        if not edits:
            return None
        if polisher is not None and line_alone:
            return polisher._polish(_trace_restoration(text, edits))
        return apply_edits(text, edits)

    native = _native_formats.load()
    if grouped_veiler is not None:
        try:
            rewrite_groups = native.rewrite_markdown_groups
        except AttributeError:
            raise ImportError(
                "Markdown detection policies need the veilkit-native-formats wheel released with this Veilkit version: "
                + _native_formats.install_hint("veilkit-native-formats")
            ) from None
        output = rewrite_groups(source, partial(_veil_group, grouped_veiler)).encode(
            "utf-8"
        )
    elif (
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
    store: KeysetWriter,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
    mode: MaskMode = "pii",
    token_mode: TokenMode = "key",
    detector: Detector | None = None,
) -> PseudonymizedFile:
    """Replace detected spans in literal prose without rewriting markup."""
    whole = _whole_mode(mode)
    veiler = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        token_mode=token_mode,
        detector=detector,
    )
    grouped = veiler if policy is not None and not whole else None
    return _veil_file(
        data,
        store,
        partial(_rewrite, whole=whole, grouped_veiler=grouped, token_mode=token_mode),
        veiler,
        kind="markdown",
    )


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    polisher: ProsePolisher | None = None,
    token_mode: TokenMode = "key",
) -> bytes:
    """Restore known tokens in literal prose with optional adjacent grammar repair."""
    if token_mode == "length" and polisher is not None:
        raise ValueError("Markdown polishing requires token_mode='key'")
    return _unveil_file(
        data,
        keyset_id,
        store,
        partial(_rewrite, restore_tokens=True, polisher=polisher),
        kind="markdown",
        token_mode=token_mode,
    )


pseudonymize = veil
restore = unveil
