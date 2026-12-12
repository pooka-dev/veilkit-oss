"""Veil CommonMark prose and opt-in extended Markdown surfaces."""

from __future__ import annotations

import re
import secrets
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from functools import partial
from string import punctuation
from unicodedata import category

from .. import _native_formats
from .._custom_rules import Allowlist
from .._detection import Detector, DictionaryMatcher
from .._edits import EditText, TextEdit, apply_edits
from .._keyset_store import KeysetEntry, KeysetNotFoundError, KeysetReader, KeysetWriter
from .._length import LengthWidth, _load_length_document
from .._policy import MaskMode, Policy, _whole_mode
from .._surfaces import SurfaceReport, _normalize_surface_items
from .._tokens import TokenMode, TokenProfile, _resolve_token_profile
from ..masking import (
    RedactStyle,
    VeiledFile,
    _Pseudonymizer,
    _extract_session,
    _redact_file,
    _veil_file,
)
from ..prose import ProsePolisher, _has_ambiguous_quotes
from ..restoration import (
    _effective_unveil_mode,
    _load_keyset_record,
    _trace_restoration,
    _unveil_file,
)

_LIMIT = 16 * 1024 * 1024
_MAX_INLINE_DEPTH = 32
_ASCII_PUNCT = frozenset(punctuation)
_ASCII_WS_RE = re.compile(r"[ \t\r\n]+")
_MARKDOWN_TOKEN = re.compile(r"veilkit-([0-9a-f]{32})-([1-9][0-9]*)-token")
_AMBIGUOUS_PROSE = re.compile(
    r"[|$<\\{}]|\A[\ufeff \t\r\n]*(?:---|\+\+\+)[ \t]*(?:\r|\n|\Z)"
)
_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)?")
_GFM_SEP_RE = re.compile(
    r"^[ ]{0,3}\|?[ \t]*:?-{1,}:?[ \t]*(?:\|[ \t]*:?-{1,}:?[ \t]*)*\|?[ \t]*$"
)
_ATX_HEADING_BODY_RE = re.compile(r"^#{1,6}(?:[ \t]+|$)")
_THEMATIC_BREAK_BODY_RE = re.compile(
    r"^(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$"
)
_SETEXT_UNDERLINE_BODY_RE = re.compile(r"^(?:=+|-+)[ \t]*$")
_LIST_MARKER_RE = re.compile(r"([ \t]*)(?:[-+*]|[0-9]{1,9}[.)])(?:[ \t]+|$)")
_YAML_KV_RE = re.compile(
    r'^([ \t]*(?:-[ \t]+)?(?:"(?:[^"\\\r\n]|\\.)*"|\'(?:[^\'\r\n]|\'\')*\'|[^:#\-\"\' \t\r\n][^:#\r\n]*?)[ \t]*:(?:[ \t]+|$))(.*)$'
)
_YAML_SEQ_LEAD_RE = re.compile(r"^[ \t]*-[ \t]+")
_YAML_LIST_RE = re.compile(r"^([ \t]*-[ \t]+)(.*)$")
_YAML_BLOCK_SCALAR_RE = re.compile(r"^[|>](?:[+-]([1-9])?|([1-9])[+-]?)?[ \t]*(?:#.*)?$")
_TOML_KV_RE = re.compile(r"^([ \t]*[^=#\r\n][^=\r\n]*?=[ \t]*)(.*)$")
_URI_AUTOLINK_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*$")
_EMAIL_AUTOLINK_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
_HTML_TYPE1_START_RE = re.compile(
    r"^<(?:pre|script|style|textarea)(?:[ \t\r\n>]|$)", re.IGNORECASE
)
_HTML_TYPE1_END_RE = re.compile(r"</(?:pre|script|style|textarea)>", re.IGNORECASE)
_HTML_TYPE6_TAGS = frozenset(
    {
        "address", "article", "aside", "base", "basefont", "blockquote", "body",
        "caption", "center", "col", "colgroup", "dd", "details", "dialog", "dir",
        "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form",
        "frame", "frameset", "h1", "h2", "h3", "h4", "h5", "h6", "head", "header",
        "hr", "html", "iframe", "legend", "li", "link", "main", "menu", "menuitem",
        "nav", "noframes", "ol", "optgroup", "option", "p", "param", "search",
        "section", "summary", "table", "tbody", "td", "tfoot", "th", "thead",
        "title", "tr", "track", "ul",
    }
)
_HTML_TYPE6_RE = re.compile(r"^</?([A-Za-z][A-Za-z0-9-]*)(?:[ \t\r\n>]|/>|$)")
_HTML_TYPE7_OPEN_RE = re.compile(
    r"^<[A-Za-z][A-Za-z0-9-]*"
    r"(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"(?:[ \t]*=[ \t]*(?:[^ \t\r\n\"'=<>`]+|'[^'\r\n]*'|\"[^\"\r\n]*\"))?)*"
    r"[ \t]*/?>[ \t]*$"
)
_HTML_TYPE7_CLOSE_RE = re.compile(r"^</[A-Za-z][A-Za-z0-9-]*[ \t]*>[ \t]*$")
_ALL_EXT_SURFACES = ("code_blocks", "frontmatter", "inline_code", "link_urls", "tables")


def _normalize_ref_label(label: str) -> str:
    """CommonMark §4.7 reference link label normalization (ASCII whitespace only)."""
    return _ASCII_WS_RE.sub(" ", label.strip(" \t\r\n")).casefold()


def _is_valid_ref_label(raw_label: str) -> bool:
    """Validate a CommonMark §4.7 link label (<=999 chars, nonempty, no unescaped [] or dangling \\)."""
    if not raw_label or len(raw_label) > 999 or not raw_label.strip(" \t\r\n"):
        return False
    i = 0
    n = len(raw_label)
    while i < n:
        ch = raw_label[i]
        if ch == "\\":
            if i + 1 >= n:
                return False
            if raw_label[i + 1] in _ASCII_PUNCT:
                i += 2
                continue
            i += 1
            continue
        if ch in ("[", "]"):
            return False
        i += 1
    return True


_ContainerPath = tuple[tuple[int, int], ...]


def _find_following_ref_label_end(
    text: str,
    after: int,
    blank_p1: list[int],
    blank_p2: list[int],
    bq_path: _ContainerPath = (),
) -> int:
    """CommonMark §4.7/§6.7: return closing `]` index if `text[after:]` begins `[]` or a valid `[label]`, else -1."""
    n = len(text)
    if after >= n or text[after] != "[":
        return -1
    if after + 1 < n and text[after + 1] == "]":
        return after + 1
    lim = min(n, after + 1001)
    j = after + 1
    while j < lim:
        ch = text[j]
        if ch == "\\" and j + 1 < lim and text[j + 1] in _ASCII_PUNCT:
            j += 2
            continue
        if ch == "[":
            return -1
        if ch == "]":
            if _has_blank_line_in(blank_p1, blank_p2, after, j):
                return -1
            raw = text[after + 1 : j]
            clean = _strip_path_continuation_lines(raw, bq_path) if bq_path else raw
            return j if _is_valid_ref_label(clean) else -1
        j += 1
    return -1


def _is_unescaped_bang(text: str, bracket_pos: int) -> bool:
    if bracket_pos <= 0 or text[bracket_pos - 1] != "!":
        return False
    bs = 0
    k = bracket_pos - 2
    while k >= 0 and text[k] == "\\":
        bs += 1
        k -= 1
    return bs % 2 == 0


def _validate_ext_flags(
    *,
    code_blocks: bool | None,
    inline_code: bool | None,
    links: bool | None,
    tables: bool | None,
    frontmatter: bool | None,
    allow_none: bool = False,
) -> None:
    for name, val in (
        ("code_blocks", code_blocks),
        ("inline_code", inline_code),
        ("links", links),
        ("tables", tables),
        ("frontmatter", frontmatter),
    ):
        if allow_none and val is None:
            continue
        if type(val) is not bool:
            raise ValueError(f"Markdown {name} must be a boolean")


def _enabled_surface_names(
    *,
    code_blocks: bool,
    inline_code: bool,
    links: bool,
    tables: bool,
    frontmatter: bool,
) -> tuple[str, ...]:
    enabled: list[str] = []
    if code_blocks:
        enabled.append("code_blocks")
    if frontmatter:
        enabled.append("frontmatter")
    if inline_code:
        enabled.append("inline_code")
    if links:
        enabled.append("link_urls")
    if tables:
        enabled.append("tables")
    return tuple(enabled)


def _markdown_token(token: str, token_mode: TokenMode) -> str:
    if token_mode in ("length", "semantic"):
        return token
    return token.removeprefix("[[").removesuffix("]]").replace(":", "-") + "-token"


def _markup_edge(character: str) -> bool:
    return (
        character.isspace()
        or character in _ASCII_PUNCT
        or category(character)[0] in {"P", "S"}
    )


def _prose_bounds(text: str) -> tuple[int, int]:
    start, end = 0, len(text)
    while start < end and _markup_edge(text[start]):
        start += 1
    while end > start and _markup_edge(text[end - 1]):
        end -= 1
    return start, end


def _merge_restore_edits(
    text: str, edit: EditText, offset: int = 0
) -> list[TextEdit]:
    """Collect token restoration edits in O(M + K log K) without quadratic overlap scans."""
    edits = [(s + offset, e + offset, r) for s, e, r in edit(text, False)]
    if "veilkit-" not in text:
        return edits
    md_edits: list[TextEdit] = []
    ei = 0
    ne = len(edits)
    for match in _MARKDOWN_TOKEN.finditer(text):
        start = match.start() + offset
        end = match.end() + offset
        while ei < ne and edits[ei][1] <= start:
            ei += 1
        if ei < ne and edits[ei][0] < end:
            continue
        known = edit(f"[[veilkit:{match[1]}:{match[2]}]]", False)
        if known:
            md_edits.append((start, end, known[0][2]))
    if md_edits:
        edits.extend(md_edits)
        edits.sort(key=lambda item: item[0])
    return edits


def _veil_group(
    veiler: _Pseudonymizer,
    parts: list[str],
    *,
    strip_guard: str = "",
    strip_guard_every: bool = False,
    guard_pending: list[bool] | None = None,
) -> list[str] | None:
    joined = "".join(parts)
    guard_len = 0
    if strip_guard and (strip_guard_every or guard_pending is None or guard_pending[0]):
        if not strip_guard_every and guard_pending is not None:
            guard_pending[0] = False
        if joined.startswith(strip_guard):
            guard_len = len(strip_guard)
        elif strip_guard.endswith(" ") and joined == strip_guard[:-1]:
            return None
    if guard_len:
        raw_spans = veiler._matched_spans(joined[guard_len:], False)
        spans = [(s + guard_len, e + guard_len, k) for s, e, k in raw_spans]
    else:
        spans = veiler._matched_spans(joined, False)
    if not spans:
        return None

    real_parts = len(parts) - (1 if guard_len and parts and parts[0] == strip_guard else 0)
    output = []
    index = offset = 0
    for part in parts:
        limit = offset + len(part)
        first, last = _prose_bounds(part) if real_parts > 1 else (0, len(part))
        if guard_len and offset < guard_len:
            first = max(first, guard_len - offset)
        edits = []
        while index < len(spans) and spans[index][0] < limit:
            start, end, kind = spans[index]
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
                        _markdown_token(
                            veiler.token(value, kind=kind), veiler.token_mode
                        ),
                    )
                )
            if end > limit:
                break
            index += 1
        output.append(apply_edits(part, edits))
        offset = limit
    return output


def _split_lines(text: str) -> list[tuple[str, str]]:
    """Split text on CR/LF/CRLF only, returning (body_without_eol, eol) pairs."""
    lines: list[tuple[str, str]] = []
    n = len(text)
    for m in _LINE_RE.finditer(text):
        chunk = m.group(0)
        if not chunk and m.start() == n:
            break
        if chunk.endswith("\r\n"):
            lines.append((chunk[:-2], "\r\n"))
        elif chunk.endswith("\n") or chunk.endswith("\r"):
            lines.append((chunk[:-1], chunk[-1]))
        else:
            lines.append((chunk, ""))
    return lines


def _apply_raw_text(
    text: str,
    edit: EditText,
    *,
    whole: bool,
    restore_tokens: bool,
    token_mode: TokenMode,
) -> str:
    if not text:
        return text
    if restore_tokens:
        edits = _merge_restore_edits(text, edit)
    else:
        edits = [
            (start, stop, _markdown_token(token, token_mode))
            for start, stop, token in edit(text, whole)
        ]
    return apply_edits(text, edits) if edits else text


# ---------------------------------------------------------------------------
# Frontmatter (YAML / TOML) rewriting
# ---------------------------------------------------------------------------


def _find_closing_quote(
    text: str, start: int, quote: str, *, double_single_quote: bool = False
) -> int:
    """Find matching closing quote starting at `start` (after opening quote), or -1."""
    n = len(text)
    escapes = quote[0] == '"'
    i = start
    while i < n:
        if escapes and text[i] == "\\" and i + 1 < n:
            i += 2
            continue
        if double_single_quote and quote == "'" and text[i : i + 2] == "''":
            i += 2
            continue
        if text.startswith(quote, i):
            return i
        i += 1
    return -1


def _split_yaml_comment(text: str) -> tuple[str, str]:
    """Split a YAML value from an unquoted trailing `# comment` (only enters quote mode at scalar start)."""
    n = len(text)
    i = 0
    while i < n and text[i] in (" ", "\t"):
        i += 1
    if i >= n:
        return text, ""
    if text[i] == '"':
        close = _find_closing_quote(text, i + 1, '"')
        if close == -1:
            return text, ""
        j = close + 1
        while j < n:
            if text[j] == "#" and text[j - 1] in (" ", "\t"):
                return text[:j], text[j:]
            j += 1
        return text, ""
    if text[i] == "'":
        close = _find_closing_quote(text, i + 1, "'", double_single_quote=True)
        if close == -1:
            return text, ""
        j = close + 1
        while j < n:
            if text[j] == "#" and text[j - 1] in (" ", "\t"):
                return text[:j], text[j:]
            j += 1
        return text, ""
    # Plain YAML scalar: apostrophes/quotes inside plain scalars (`O'Brien`, `the '90s`) are literal text.
    j = i
    while j < n:
        if text[j] == "#" and (j == 0 or text[j - 1] in (" ", "\t")):
            return text[:j], text[j:]
        j += 1
    return text, ""


def _rewrite_yaml_flow(text: str, rewrite_raw) -> str:
    """Rewrite values inside a YAML flow sequence `[...]` or mapping `{...}` (multiline & comment safe)."""
    n = len(text)
    out: list[str] = []
    i = 0
    containers: list[str] = []
    expect_key: list[bool] = []
    at_value_start = True
    while i < n:
        ch = text[i]
        if ch in (" ", "\t", "\r", "\n"):
            out.append(ch)
            i += 1
            continue
        if ch == "#" and (i == 0 or text[i - 1] in (" ", "\t", "\r", "\n")):
            j = i
            while j < n and text[j] not in ("\r", "\n"):
                j += 1
            out.append(text[i:j])
            i = j
            continue
        if ch == "[":
            containers.append("[")
            expect_key.append(False)
            at_value_start = True
            out.append(ch)
            i += 1
            continue
        if ch == "{":
            containers.append("{")
            expect_key.append(True)
            at_value_start = True
            out.append(ch)
            i += 1
            continue
        if ch in ("]", "}"):
            if containers:
                containers.pop()
                expect_key.pop()
            at_value_start = False
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            if containers and containers[-1] == "{":
                expect_key[-1] = True
            at_value_start = True
            out.append(ch)
            i += 1
            continue
        if ch == ":" and containers and containers[-1] == "{" and expect_key[-1]:
            expect_key[-1] = False
            at_value_start = True
            out.append(ch)
            i += 1
            continue
        if at_value_start and ch in ('"', "'"):
            close = _find_closing_quote(
                text, i + 1, ch, double_single_quote=(ch == "'")
            )
            if close != -1:
                if containers and containers[-1] == "{" and expect_key[-1]:
                    out.append(text[i : close + 1])
                else:
                    out.append(ch + rewrite_raw(text[i + 1 : close]) + ch)
                at_value_start = False
                i = close + 1
                continue
            out.append(text[i:])
            break
        in_key = bool(containers and containers[-1] == "{" and expect_key[-1])
        stop_chars = ",[]{}:\r\n" if in_key else ",[]{}\r\n"
        j = i
        while j < n and text[j] not in stop_chars:
            if text[j] == "#" and (j == i or text[j - 1] in (" ", "\t")):
                break
            j += 1
        seg = text[i:j]
        if in_key:
            out.append(seg)
        else:
            lead = len(seg) - len(seg.lstrip(" \t"))
            trail = len(seg) - len(seg.rstrip(" \t"))
            core = seg[lead : len(seg) - trail] if trail else seg[lead:]
            if core:
                out.append(seg[:lead] + rewrite_raw(core) + (seg[len(seg) - trail :] if trail else ""))
            else:
                out.append(seg)
        at_value_start = False
        i = j
    return "".join(out)


def _rewrite_quoted_scalar(
    value_part: str, rewrite_raw, *, double_single_quote: bool = False
) -> str:
    """Rewrite a single YAML/TOML scalar value preserving outer quotes and # comments."""
    stripped = value_part.lstrip(" \t")
    leading = value_part[: len(value_part) - len(stripped)]
    if not stripped:
        return value_part
    if double_single_quote and stripped[0] in ("[", "{"):
        return leading + _rewrite_yaml_flow(stripped, rewrite_raw)
    quote_choices = ('"', "'") if double_single_quote else ('"""', "'''", '"', "'")
    for quote in quote_choices:
        if stripped.startswith(quote):
            close = _find_closing_quote(
                stripped, len(quote), quote, double_single_quote=double_single_quote
            )
            if close != -1:
                inner = stripped[len(quote) : close]
                rest = stripped[close + len(quote) :]
                return leading + quote + rewrite_raw(inner) + quote + rest
            return value_part
    if double_single_quote:
        val, comment = _split_yaml_comment(stripped)
    else:
        val, comment = _split_toml_comment(stripped)
    core = val.rstrip(" \t")
    pad = val[len(core) :]
    if not core:
        return value_part
    return leading + rewrite_raw(core) + pad + comment


def _split_toml_comment(text: str) -> tuple[str, str]:
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in ('"', "'"):
            q = text[i : i + 3] if text[i : i + 3] in ('"""', "'''") else ch
            close = _find_closing_quote(text, i + len(q), q)
            if close == -1:
                return text, ""
            i = close + len(q)
            continue
        if ch == "#":
            return text[:i], text[i:]
        i += 1
    return text, ""


def _rewrite_toml_structured(text: str, rewrite_raw) -> str:
    """Rewrite values inside TOML inline arrays `[...]` and inline tables `{...}` (multiline-safe)."""
    n = len(text)
    out: list[str] = []
    i = 0
    containers: list[str] = []
    expect_key: list[bool] = []
    while i < n:
        ch = text[i]
        if ch in (" ", "\t", "\r", "\n"):
            out.append(ch)
            i += 1
            continue
        if ch == "#":
            # Line comment inside multiline array/table
            j = i
            while j < n and text[j] not in ("\r", "\n"):
                j += 1
            out.append(text[i:j])
            i = j
            continue
        if ch == "[":
            containers.append("[")
            expect_key.append(False)
            out.append(ch)
            i += 1
            continue
        if ch == "{":
            containers.append("{")
            expect_key.append(True)
            out.append(ch)
            i += 1
            continue
        if ch in ("]", "}"):
            if containers:
                containers.pop()
                expect_key.pop()
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            if containers and containers[-1] == "{":
                expect_key[-1] = True
            out.append(ch)
            i += 1
            continue
        if ch == "=" and containers and containers[-1] == "{" and expect_key[-1]:
            expect_key[-1] = False
            out.append(ch)
            i += 1
            continue
        if ch in ('"', "'"):
            q = text[i : i + 3] if text[i : i + 3] in ('"""', "'''") else ch
            close = _find_closing_quote(text, i + len(q), q)
            if close != -1:
                if containers and containers[-1] == "{" and expect_key[-1]:
                    out.append(text[i : close + len(q)])
                else:
                    out.append(q + rewrite_raw(text[i + len(q) : close]) + q)
                i = close + len(q)
                continue
            out.append(text[i:])
            break
        in_key = bool(containers and containers[-1] == "{" and expect_key[-1])
        stop_chars = ',[]{}="\'\r\n#' if in_key else ',[]{}"\'\r\n#'
        j = i
        while j < n and text[j] not in stop_chars:
            j += 1
        seg = text[i:j]
        if in_key:
            out.append(seg)
        else:
            lead = len(seg) - len(seg.lstrip(" \t"))
            trail = len(seg) - len(seg.rstrip(" \t"))
            core = seg[lead : len(seg) - trail] if trail else seg[lead:]
            if core:
                out.append(
                    seg[:lead] + rewrite_raw(core) + (seg[len(seg) - trail :] if trail else "")
                )
            else:
                out.append(seg)
        i = j
    return "".join(out)


def _split_frontmatter(source: str) -> tuple[str, str]:
    """Split optional column-0 YAML (`---`) or TOML (`+++`) frontmatter (allowing leading UTF-8 BOM)."""
    lines = _split_lines(source)
    if not lines:
        return "", source
    first_body, first_eol = lines[0]
    first_no_bom = first_body.removeprefix("\ufeff")
    first_delim = first_no_bom.rstrip(" \t")
    if first_delim not in ("---", "+++") or not first_eol:
        return "", source
    delim = first_delim
    pos = len(first_body) + len(first_eol)
    for idx in range(1, len(lines)):
        body, eol = lines[idx]
        pos += len(body) + len(eol)
        cand = body.rstrip(" \t")
        if cand == delim or (delim == "---" and cand == "..."):
            return source[:pos], source[pos:]
    return "", source


def _common_leading_indent(lines: list[tuple[str, str]]) -> str:
    """Return the longest common leading whitespace prefix across non-blank lines."""
    non_blank = [b for b, _ in lines if b.strip(" \t")]
    if not non_blank:
        return ""
    prefixes: list[str] = []
    for b in non_blank:
        k = 0
        while k < len(b) and b[k] in (" ", "\t"):
            k += 1
        prefixes.append(b[:k])
    common = prefixes[0]
    for p in prefixes[1:]:
        m = 0
        limit = min(len(common), len(p))
        while m < limit and common[m] == p[m]:
            m += 1
        common = common[:m]
    return common


def _strip_visual_cols(
    line: str, target_cols: int, *, start_col: int = 0, extra_indent: int = 0
) -> tuple[str, str]:
    """Strip up to `target_cols` visual columns of leading spaces/tabs, returning (prefix, rest)."""
    if target_cols <= extra_indent:
        return "", line
    col = start_col
    acc = extra_indent
    i = 0
    n = len(line)
    while i < n and acc < target_cols:
        ch = line[i]
        if ch == " ":
            acc += 1
            col += 1
            i += 1
        elif ch == "\t":
            step = 4 - (col % 4)
            acc += step
            col += step
            i += 1
        else:
            break
    return line[:i], line[i:]


def _rewrite_multiline_per_line(
    run_bodies: list[str],
    run_prefixes: list[str],
    run_eols: list[str],
    *,
    span_veiler: _Pseudonymizer | None,
    edit: EditText | None,
    token_mode: TokenMode,
) -> str | None:
    """Detect spans across joined lines and apply replacements per-line, preserving exact prefixes, EOLs, and kind."""
    joined = "\n".join(run_bodies)
    line_starts: list[int] = []
    acc = 0
    for b in run_bodies:
        line_starts.append(acc)
        acc += len(b) + 1

    per_line_edits: list[list[TextEdit]] = [[] for _ in run_bodies]
    if span_veiler is not None:
        raw_spans = span_veiler._matched_spans(joined, False)
        if not raw_spans:
            return None
        for s, e, kind in raw_spans:
            li = bisect_right(line_starts, s) - 1
            cur_pos = s
            k = li
            while cur_pos < e and k < len(run_bodies):
                l_start = line_starts[k]
                l_end = l_start + len(run_bodies[k])
                seg_s = max(cur_pos, l_start)
                seg_e = min(e, l_end)
                if seg_e > seg_s:
                    frag = run_bodies[k][seg_s - l_start : seg_e - l_start]
                    rep = _markdown_token(span_veiler.token(frag, kind=kind), token_mode)
                    per_line_edits[k].append((seg_s - l_start, seg_e - l_start, rep))
                cur_pos = l_end + 1
                k += 1
    elif edit is not None:
        raw_edits = edit(joined, False)
        if not raw_edits:
            return None
        for s, e, tok in raw_edits:
            li = bisect_right(line_starts, s) - 1
            cur_pos = s
            k = li
            while cur_pos < e and k < len(run_bodies):
                l_start = line_starts[k]
                l_end = l_start + len(run_bodies[k])
                seg_s = max(cur_pos, l_start)
                seg_e = min(e, l_end)
                if seg_e > seg_s:
                    frag = run_bodies[k][seg_s - l_start : seg_e - l_start]
                    if "\n" not in joined[s:e]:
                        rep = _markdown_token(tok, token_mode)
                    else:
                        sub_edits = edit(frag, True)
                        rep = (
                            apply_edits(
                                frag,
                                [
                                    (ss, se, _markdown_token(st, token_mode))
                                    for ss, se, st in sub_edits
                                ],
                            )
                            if sub_edits
                            else _markdown_token(tok, token_mode)
                        )
                    per_line_edits[k].append((seg_s - l_start, seg_e - l_start, rep))
                cur_pos = l_end + 1
                k += 1
    else:
        return None

    return "".join(
        p_k + (apply_edits(b_k, ed_k) if ed_k else b_k) + e_k
        for p_k, b_k, ed_k, e_k in zip(run_prefixes, run_bodies, per_line_edits, run_eols)
    )


def _rewrite_indented_block_joined(
    block_lines: list[tuple[str, str]],
    rewrite_raw,
    *,
    fixed_prefix: str | None = None,
    bq_depth: int = 0,
    strip_code_indent: int = 0,
    explicit_prefixes: list[str] | None = None,
    whole: bool = False,
    edit: EditText | None = None,
    span_veiler: _Pseudonymizer | None = None,
    restore_tokens: bool = False,
    token_mode: TokenMode = "key",
) -> str:
    """Rewrite a multiline indented/blockquote block while preserving blank lines, EOLs, and mixed prefixes."""
    if not block_lines:
        return ""

    def is_blank_line(b: str, exp_p: str | None) -> bool:
        if exp_p is not None:
            return not b[len(exp_p) :].strip(" \t")
        if bq_depth > 0:
            return not _strip_bq_prefix_cols(b, max_depth=bq_depth)[1].strip(" \t")
        return not b.strip(" \t")

    def extract_prefix_body(b: str, exp_p: str | None, fallback_common: str) -> tuple[str, str]:
        if exp_p is not None:
            return exp_p, b[len(exp_p) :]
        if bq_depth > 0:
            bp, rest, _, ei, col = _strip_bq_prefix_cols(b, max_depth=bq_depth)
            if strip_code_indent > 0:
                sp, body_rest = _strip_visual_cols(
                    rest, strip_code_indent, start_col=col, extra_indent=ei
                )
                return bp + sp, body_rest
            return bp, rest
        if strip_code_indent > 0:
            return _strip_visual_cols(b, strip_code_indent)
        if fixed_prefix is not None:
            if b.startswith(fixed_prefix):
                return fixed_prefix, b[len(fixed_prefix) :]
            sp = len(b) - len(b.lstrip(" \t"))
            return b[:sp], b[sp:]
        if fallback_common and b.startswith(fallback_common):
            return fallback_common, b[len(fallback_common) :]
        sp = len(b) - len(b.lstrip(" \t"))
        return b[:sp], b[sp:]

    fallback_common = (
        ""
        if (explicit_prefixes is not None or bq_depth > 0 or strip_code_indent > 0 or fixed_prefix is not None)
        else _common_leading_indent(block_lines)
    )
    has_nl_redact_label = bool(
        span_veiler is not None
        and getattr(span_veiler, "_redact_label", None)
        and "\n" in str(span_veiler._redact_label)
    )

    out: list[str] = []
    n = len(block_lines)
    i = 0
    while i < n:
        exp_i = explicit_prefixes[i] if explicit_prefixes is not None else None
        if is_blank_line(block_lines[i][0], exp_i):
            out.append(block_lines[i][0] + block_lines[i][1])
            i += 1
            continue
        j = i
        while j < n:
            exp_j = explicit_prefixes[j] if explicit_prefixes is not None else None
            if is_blank_line(block_lines[j][0], exp_j):
                break
            j += 1

        run_prefixes: list[str] = []
        run_bodies: list[str] = []
        run_eols: list[str] = []
        for k in range(i, j):
            b, e = block_lines[k]
            exp_k = explicit_prefixes[k] if explicit_prefixes is not None else None
            p_k, body_k = extract_prefix_body(b, exp_k, fallback_common)
            run_prefixes.append(p_k)
            run_bodies.append(body_k)
            run_eols.append(e)

        if whole:
            for p_k, body_k, e_k in zip(run_prefixes, run_bodies, run_eols):
                out.append(p_k + rewrite_raw(body_k) + e_k)
            i = j
            continue

        joined = "\n".join(run_bodies)
        uniform_prefix = len(set(run_prefixes)) == 1
        # Preserve exact CRLF/CR/mixed EOLs rather than collapsing lines and losing non-LF endings on unveil.
        non_lf_or_mixed_eol = any(e not in ("", "\n") for e in run_eols)
        yaml_auto_indent = (
            explicit_prefixes is None
            and bq_depth == 0
            and strip_code_indent == 0
            and fixed_prefix is None
        )
        safe_to_collapse = (
            uniform_prefix
            and not non_lf_or_mixed_eol
            and not has_nl_redact_label
            and not (yaml_auto_indent and len(run_bodies) > 1 and run_bodies[0][:1] in (" ", "\t"))
        )

        if not restore_tokens and (span_veiler is not None or edit is not None) and not safe_to_collapse:
            rendered = _rewrite_multiline_per_line(
                run_bodies,
                run_prefixes,
                run_eols,
                span_veiler=span_veiler,
                edit=edit,
                token_mode=token_mode,
            )
            if rendered is None:
                for k in range(i, j):
                    out.append(block_lines[k][0] + block_lines[k][1])
            else:
                out.append(rendered)
            i = j
            continue

        rewritten = rewrite_raw(joined)
        if rewritten == joined:
            for k in range(i, j):
                out.append(block_lines[k][0] + block_lines[k][1])
            i = j
            continue
        new_lines = rewritten.split("\n")
        if len(new_lines) == len(run_bodies):
            for p_k, nb, e_k in zip(run_prefixes, new_lines, run_eols):
                out.append(p_k + nb + e_k)
        else:
            default_eol = next((e for e in run_eols if e), "\n")
            last_eol = run_eols[-1]
            p0 = run_prefixes[0]
            for idx_n, nb in enumerate(new_lines):
                eol = last_eol if idx_n == len(new_lines) - 1 else default_eol
                out.append(p0 + nb + eol)
        i = j
    return "".join(out)


def _consume_yaml_value(
    inner: list[tuple[str, str]],
    idx: int,
    prefix_part: str,
    val_part: str,
    eol: str,
    item_indent: int,
    rewrite_raw,
    *,
    whole: bool = False,
    edit: EditText | None = None,
    span_veiler: _Pseudonymizer | None = None,
    restore_tokens: bool = False,
    token_mode: TokenMode = "key",
) -> tuple[str, int]:
    """Rewrite a YAML mapping or sequence value (block scalar, multiline quote, multiline flow, or inline)."""
    n = len(inner)
    val_s = val_part.lstrip(" \t")
    lead_ws = val_part[: len(val_part) - len(val_s)]
    # 1. YAML block scalar `|` / `>`
    bm = _YAML_BLOCK_SCALAR_RE.match(val_s)
    if bm:
        ind_digit = bm.group(1) or bm.group(2)
        explicit_ind = (item_indent + int(ind_digit)) if ind_digit else 0
        chunks = [prefix_part + val_part + eol]
        j = idx + 1
        blk: list[tuple[str, str]] = []
        while j < n:
            b2, e2 = inner[j]
            if b2.strip(" \t") and _visual_indent(b2) <= item_indent:
                break
            blk.append((b2, e2))
            j += 1
        chunks.append(
            _rewrite_indented_block_joined(
                blk,
                rewrite_raw,
                strip_code_indent=explicit_ind,
                whole=whole,
                edit=edit,
                span_veiler=span_veiler,
                restore_tokens=restore_tokens,
                token_mode=token_mode,
            )
        )
        return "".join(chunks), j
    # 2. Multiline double/single-quoted YAML scalar
    if val_s and val_s[0] in ('"', "'"):
        q = val_s[0]
        close = _find_closing_quote(val_s, 1, q, double_single_quote=(q == "'"))
        if close == -1:
            chunks = [val_s[1:] + eol]
            j = idx + 1
            found_close = False
            after_quote = ""
            while j < n:
                b2, e2 = inner[j]
                c2 = _find_closing_quote(b2, 0, q, double_single_quote=(q == "'"))
                if c2 != -1:
                    chunks.append(b2[:c2])
                    after_quote = b2[c2 + 1 :] + e2
                    found_close = True
                    j += 1
                    break
                chunks.append(b2 + e2)
                j += 1
            if found_close:
                full_inner = "".join(chunks)
                return (
                    prefix_part + lead_ws + q + rewrite_raw(full_inner) + q + after_quote,
                    j,
                )
    # 3. Single or multiline YAML flow collection `[...]` or `{...}`
    if val_s and val_s[0] in ("[", "{"):
        buf = val_part + eol
        j = idx + 1
        flow_stack: list[str] = []
        expect_key_stack: list[bool] = []
        open_q, at_val_start = _yaml_flow_state(val_part, None, True, flow_stack, expect_key_stack)
        while (flow_stack or open_q is not None) and j < n:
            b2, e2 = inner[j]
            buf += b2 + e2
            open_q, at_val_start = _yaml_flow_state(b2, open_q, at_val_start, flow_stack, expect_key_stack)
            j += 1
        return prefix_part + _rewrite_yaml_flow(buf, rewrite_raw), j
    return (
        prefix_part
        + _rewrite_quoted_scalar(val_part, rewrite_raw, double_single_quote=True)
        + eol,
        idx + 1,
    )


def _rewrite_frontmatter(
    fm_text: str,
    rewrite_raw,
    *,
    whole: bool = False,
    edit: EditText | None = None,
    span_veiler: _Pseudonymizer | None = None,
    restore_tokens: bool = False,
    token_mode: TokenMode = "key",
) -> str:
    lines = _split_lines(fm_text)
    if len(lines) < 2:
        return fm_text
    delim = lines[0][0].removeprefix("\ufeff").rstrip(" \t")
    is_toml = delim == "+++"
    out: list[str] = [lines[0][0] + lines[0][1]]
    inner = lines[1:-1]
    n = len(inner)
    idx = 0

    if not is_toml:
        while idx < n:
            body, eol = inner[idx]
            stripped = body.lstrip(" \t")
            if not stripped or stripped.startswith("#") or stripped.rstrip(" \t") == "-":
                out.append(body + eol)
                idx += 1
                continue
            kv = _YAML_KV_RE.match(body)
            if kv:
                # For sequence-mapping lines like `  - bio: |`, indent is column of `bio`, not `-`!
                seq_m = _YAML_SEQ_LEAD_RE.match(kv.group(1))
                key_indent = len(seq_m.group(0).expandtabs(4)) if seq_m else _visual_indent(body)
                rendered, idx = _consume_yaml_value(
                    inner,
                    idx,
                    kv.group(1),
                    kv.group(2),
                    eol,
                    key_indent,
                    rewrite_raw,
                    whole=whole,
                    edit=edit,
                    span_veiler=span_veiler,
                    restore_tokens=restore_tokens,
                    token_mode=token_mode,
                )
                out.append(rendered)
                continue
            lm = _YAML_LIST_RE.match(body)
            if lm:
                item_indent = _visual_indent(body)
                rendered, idx = _consume_yaml_value(
                    inner,
                    idx,
                    lm.group(1),
                    lm.group(2),
                    eol,
                    item_indent,
                    rewrite_raw,
                    whole=whole,
                    edit=edit,
                    span_veiler=span_veiler,
                    restore_tokens=restore_tokens,
                    token_mode=token_mode,
                )
                out.append(rendered)
                continue
            rendered, idx = _consume_yaml_value(
                inner,
                idx,
                "",
                body,
                eol,
                _visual_indent(body),
                rewrite_raw,
                whole=whole,
                edit=edit,
                span_veiler=span_veiler,
                restore_tokens=restore_tokens,
                token_mode=token_mode,
            )
            out.append(rendered)
            continue
    else:
        # TOML frontmatter
        while idx < n:
            body, eol = inner[idx]
            stripped = body.lstrip(" \t")
            if not stripped or stripped.startswith("#") or stripped.startswith("["):
                out.append(body + eol)
                idx += 1
                continue
            kv = _TOML_KV_RE.match(body)
            if not kv:
                out.append(body + eol)
                idx += 1
                continue
            key_part, val_part = kv.group(1), kv.group(2)
            val_s = val_part.lstrip(" \t")
            lead_ws = val_part[: len(val_part) - len(val_s)]
            if val_s.startswith('"""') or val_s.startswith("'''"):
                q = val_s[:3]
                close = _find_closing_quote(val_s, 3, q)
                if close != -1:
                    out.append(
                        key_part + lead_ws + q + rewrite_raw(val_s[3:close]) + q + val_s[close + 3 :] + eol
                    )
                    idx += 1
                    continue
                chunks = [val_s[3:] + eol]
                j = idx + 1
                found_close = False
                after_q = ""
                while j < n:
                    b2, e2 = inner[j]
                    c2 = _find_closing_quote(b2, 0, q)
                    if c2 != -1:
                        chunks.append(b2[:c2])
                        after_q = b2[c2 + 3 :] + e2
                        found_close = True
                        j += 1
                        break
                    chunks.append(b2 + e2)
                    j += 1
                if found_close:
                    out.append(key_part + lead_ws + q + rewrite_raw("".join(chunks)) + q + after_q)
                    idx = j
                    continue
                out.append(body + eol)
                idx += 1
                continue
            if val_s and val_s[0] in ("[", "{"):
                buf = val_part + eol
                j = idx + 1
                depth, open_ml = _toml_struct_state(val_part, None)
                while (depth > 0 or open_ml is not None) and j < n:
                    b2, e2 = inner[j]
                    buf += b2 + e2
                    d_delta, open_ml = _toml_struct_state(b2, open_ml)
                    depth += d_delta
                    j += 1
                out.append(key_part + _rewrite_toml_structured(buf, rewrite_raw))
                idx = j
                continue
            out.append(key_part + _rewrite_quoted_scalar(val_part, rewrite_raw) + eol)
            idx += 1

    out.append(lines[-1][0] + lines[-1][1])
    return "".join(out)


def _yaml_flow_state(
    line: str,
    open_quote: str | None,
    at_value_start: bool,
    containers: list[str],
    expect_key: list[bool],
) -> tuple[str | None, bool]:
    """Track YAML flow container/key stacks and open multi-line quotes across lines (mirrors `_rewrite_yaml_flow`)."""
    i = 0
    n = len(line)
    if open_quote is not None:
        close = _find_closing_quote(
            line, 0, open_quote, double_single_quote=(open_quote == "'")
        )
        if close == -1:
            return open_quote, False
        i = close + 1
        open_quote = None
        at_value_start = False
    while i < n:
        ch = line[i]
        if ch in (" ", "\t"):
            i += 1
            continue
        if at_value_start and ch in ('"', "'"):
            close = _find_closing_quote(
                line, i + 1, ch, double_single_quote=(ch == "'")
            )
            if close == -1:
                return ch, False
            i = close + 1
            at_value_start = False
            continue
        if ch == "#" and (i == 0 or line[i - 1] in (" ", "\t")):
            break
        if ch == "[":
            containers.append("[")
            expect_key.append(False)
            at_value_start = True
        elif ch == "{":
            containers.append("{")
            expect_key.append(True)
            at_value_start = True
        elif ch in ("]", "}"):
            if containers:
                containers.pop()
                expect_key.pop()
            at_value_start = False
        elif ch == ",":
            if containers and containers[-1] == "{":
                expect_key[-1] = True
            at_value_start = True
        elif ch == ":" and containers and containers[-1] == "{" and expect_key[-1]:
            expect_key[-1] = False
            at_value_start = True
        else:
            at_value_start = False
        i += 1
    return None, at_value_start


def _toml_struct_state(line: str, open_ml: str | None) -> tuple[int, str | None]:
    depth = 0
    i = 0
    n = len(line)
    if open_ml is not None:
        close = _find_closing_quote(line, 0, open_ml)
        if close == -1:
            return 0, open_ml
        i = close + len(open_ml)
        open_ml = None
    while i < n:
        ch = line[i]
        if ch == "#":
            break
        if ch in ('"', "'"):
            q = line[i : i + 3] if line[i : i + 3] in ('"""', "'''") else ch
            close = _find_closing_quote(line, i + len(q), q)
            if close == -1:
                return depth, (q if len(q) == 3 else None)
            i = close + len(q)
            continue
        if ch in ("[", "{"):
            depth += 1
        elif ch in ("]", "}"):
            depth -= 1
        i += 1
    return depth, None


# ---------------------------------------------------------------------------
# pulldown-cmark Exact Prose Span Oracle
# ---------------------------------------------------------------------------


_PROBE_NEVER_FLIP = frozenset("\r\n*_`\\[]()<>!&~-#+=:|\"' ")


def _make_zero_growth_probe(text: str) -> tuple[str, int] | None:
    """Create a same-length, <=0 UTF-8-growth, CommonMark-structure-preserving probe flip.

    Returns (replacement, flipped_offset) where `len(replacement) == len(text)`,
    `len(replacement.encode("utf-8")) <= len(text.encode("utf-8"))`, and
    `replacement[flipped_offset] != text[flipped_offset]`.
    """
    if not text:
        return None
    n = len(text)
    for idx in range(n):
        ch = text[idx]
        if ch.isascii() and ch.isdigit():
            # Neither '8' nor '9' can ever form a paragraph-interrupting `1.`/`1)` ordered list.
            f = "9" if ch == "8" else "8"
            return text[:idx] + f + text[idx + 1 :], idx
        if ch.isascii() and ch.isalpha():
            # Neither 'q' nor 'z' starts any CommonMark §4.6 Type 1/6 HTML block tag.
            f = "z" if ch == "q" else "q"
            return text[:idx] + f + text[idx + 1 :], idx
        if ch.isalnum():
            # Non-ASCII word char (>=2 UTF-8 bytes) -> 2-byte UTF-8 letter 'á'/'é':
            # <=0 UTF-8 growth, same word flanking class, never starts ASCII HTML/list/scheme.
            f = "\u00e9" if ch == "\u00e1" else "\u00e1"
            return text[:idx] + f + text[idx + 1 :], idx
    for idx in range(n):
        ch = text[idx]
        if (
            ch not in _PROBE_NEVER_FLIP
            and not ch.isspace()
            and (ch in _ASCII_PUNCT or category(ch)[0] in ("P", "S"))
        ):
            f = "$" if ch == "%" else "%"
            return text[:idx] + f + text[idx + 1 :], idx
    for idx in range(n):
        if text[idx] == " ":
            return text[:idx] + "\x0c" + text[idx + 1 :], idx
    return None


def _probe_native_prose_spans(
    source: str, *, classify_prose: bool = False
) -> list[tuple[int, int, bool]]:
    """Use pulldown-cmark itself in ONE zero-growth O(n) pass to obtain exact prose intervals.

    Never expands UTF-8 byte length, so documents up to the full 16 MiB `TEXT_LIMIT` stay
    strictly single-pass O(n) with exact byte-for-byte alignment.
    """
    if not source:
        return []
    native = _native_formats.load()
    metas: list[tuple[int, int, bool]] = []
    if classify_prose:
        def cb(text: str, line_alone: bool = False) -> str | None:
            res = _make_zero_growth_probe(text)
            if res is None:
                return None
            rep, foff = res
            metas.append((len(text), foff, line_alone))
            return rep

        out = native.rewrite_markdown(source, cb, classify_prose=True)
    else:
        def cb_simple(text: str) -> str | None:
            res = _make_zero_growth_probe(text)
            if res is None:
                return None
            rep, foff = res
            metas.append((len(text), foff, False))
            return rep

        out = native.rewrite_markdown(source, cb_simple)

    intervals: list[tuple[int, int, bool]] = []
    cursor = 0
    n = len(source)
    for slen, foff, line_alone in metas:
        # Advance cursor to the next differing character in O(log gap) slice comparisons
        if cursor < n and source[cursor] == out[cursor]:
            step = 1
            while cursor + step < n and source[cursor : cursor + step] == out[cursor : cursor + step]:
                cursor += step
                step <<= 1
            lo, hi = cursor, min(n, cursor + step)
            while lo < hi:
                mid = (lo + hi) // 2
                if source[lo : mid + 1] == out[lo : mid + 1]:
                    lo = mid + 1
                else:
                    hi = mid
            cursor = lo
        start = cursor - foff
        end = start + slen
        intervals.append((start, end, line_alone))
        cursor = end
    return intervals


def _complement_spans(
    total_len: int, prose_spans: list[tuple[int, int, bool]]
) -> list[tuple[int, int]]:
    gaps: list[tuple[int, int]] = []
    cursor = 0
    for start, end, _ in prose_spans:
        if start > cursor:
            gaps.append((cursor, start))
        cursor = end
    if cursor < total_len:
        gaps.append((cursor, total_len))
    return gaps


# ---------------------------------------------------------------------------
# O(n log n) Inline Indexing & CommonMark §4.7 / §6.1–§6.7 Parsers
# ---------------------------------------------------------------------------


def _index_backtick_runs(text: str) -> dict[int, list[int]]:
    by_len: dict[int, list[int]] = {}
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "`":
            j = i + 1
            while j < n and text[j] == "`":
                j += 1
            by_len.setdefault(j - i, []).append(i)
            i = j
        else:
            i += 1
    return by_len


def _find_closing_backticks_indexed(
    by_len: dict[int, list[int]], start: int, count: int
) -> int:
    positions = by_len.get(count)
    if not positions:
        return -1
    idx = bisect_left(positions, start)
    return positions[idx] if idx < len(positions) else -1


def _index_blank_lines(text: str) -> tuple[list[int], list[int]]:
    p1: list[int] = []
    p2: list[int] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\n" or ch == "\r":
            first_nl = i
            j = i + 2 if (ch == "\r" and i + 1 < n and text[i + 1] == "\n") else i + 1
            while j < n and text[j] in (" ", "\t"):
                j += 1
            if j < n and text[j] in ("\n", "\r"):
                p1.append(first_nl)
                p2.append(j)
            i = j
        else:
            i += 1
    return p1, p2


def _has_blank_line_in(
    blank_p1: list[int], blank_p2: list[int], start: int, end: int
) -> bool:
    if not blank_p1:
        return False
    idx = bisect_left(blank_p1, start)
    return idx < len(blank_p1) and blank_p2[idx] < end


def _skip_ws_and_path(
    text: str,
    pos: int,
    bq_path: _ContainerPath,
    *,
    allow_multi_nl: bool = False,
) -> int:
    """Skip horizontal whitespace and newline(s) + continuation container `>` markers for `bq_path`."""
    n = len(text)
    i = pos
    while i < n and text[i] in (" ", "\t"):
        i += 1
    nl_count = 0
    while i < n and text[i] in ("\r", "\n"):
        if not allow_multi_nl and nl_count >= 1:
            break
        i += 2 if (text[i] == "\r" and i + 1 < n and text[i + 1] == "\n") else 1
        nl_count += 1
        if bq_path:
            eol_s, _ = _line_eol_end(text, i)
            pref, _, matched, _, _, _ = _strip_path_cols(text[i:eol_s], bq_path)
            if matched:
                i += len(pref)
        while i < n and text[i] in (" ", "\t"):
            i += 1
    return i


def _skip_inline_html(
    text: str,
    k: int,
    dq_positions: list[int],
    sq_positions: list[int],
    blank_p1: list[int],
    blank_p2: list[int],
    cache: dict[str, int],
    *,
    bq_path: _ContainerPath = (),
) -> int:
    """Return end index after a valid CommonMark §6.6 inline HTML tag/comment, or -1 (O(n log n))."""
    n = len(text)
    if k + 2 >= n or text[k] != "<":
        return -1
    nxt = text[k + 1]
    # Comment <!-- ... -->
    if text.startswith("<!--", k):
        if k >= cache.get("no_comment", n):
            return -1
        # CommonMark §6.6: `<!-->` and `<!--->` are valid comments
        if text.startswith("<!-->", k):
            return k + 5
        if text.startswith("<!--->", k):
            return k + 6
        end = text.find("-->", k + 4)
        if end == -1:
            cache["no_comment"] = k
            return -1
        if _has_blank_line_in(blank_p1, blank_p2, k, end + 3):
            return -1
        return end + 3
    # Processing instruction <? ... ?>
    if nxt == "?":
        if k >= cache.get("no_pi", n):
            return -1
        end = text.find("?>", k + 2)
        if end == -1:
            cache["no_pi"] = k
            return -1
        if _has_blank_line_in(blank_p1, blank_p2, k, end + 2):
            return -1
        return end + 2
    # CDATA <![CDATA[ ... ]]>
    if text.startswith("<![CDATA[", k):
        if k >= cache.get("no_cdata", n):
            return -1
        end = text.find("]]>", k + 9)
        if end == -1:
            cache["no_cdata"] = k
            return -1
        if _has_blank_line_in(blank_p1, blank_p2, k, end + 3):
            return -1
        return end + 3
    # Declaration <!A ... >
    if nxt == "!" and k + 2 < n and text[k + 2].isascii() and text[k + 2].isalpha():
        if k >= cache.get("no_decl", n):
            return -1
        end = text.find(">", k + 3)
        if end == -1:
            cache["no_decl"] = k
            return -1
        if _has_blank_line_in(blank_p1, blank_p2, k, end + 1):
            return -1
        return end + 1
    # Closing tag </tag >
    if nxt == "/":
        j = k + 2
        if j >= n or not (text[j].isascii() and text[j].isalpha()):
            return -1
        j += 1
        while j < n and (text[j].isascii() and (text[j].isalnum() or text[j] == "-")):
            j += 1
        j = _skip_ws_and_path(text, j, bq_path, allow_multi_nl=True)
        if j < n and text[j] == ">" and not _has_blank_line_in(blank_p1, blank_p2, k, j + 1):
            return j + 1
        return -1
    # Open tag <tag attr="val" ...>
    if not (nxt.isascii() and nxt.isalpha()):
        return -1
    j = k + 2
    while j < n and (text[j].isascii() and (text[j].isalnum() or text[j] == "-")):
        j += 1
    while j < n:
        ws_start = j
        j = _skip_ws_and_path(text, j, bq_path, allow_multi_nl=True)
        if j >= n:
            return -1
        if text[j] == ">":
            return (j + 1) if not _has_blank_line_in(blank_p1, blank_p2, k, j + 1) else -1
        if text[j] == "/" and j + 1 < n and text[j + 1] == ">":
            return (j + 2) if not _has_blank_line_in(blank_p1, blank_p2, k, j + 2) else -1
        if j == ws_start:
            return -1
        # Attribute name
        if not ((text[j].isascii() and text[j].isalpha()) or text[j] in ("_", ":")):
            return -1
        j += 1
        while j < n and (
            (text[j].isascii() and text[j].isalnum()) or text[j] in ("_", ".", ":", "-")
        ):
            j += 1
        save = j
        j = _skip_ws_and_path(text, j, bq_path, allow_multi_nl=True)
        if j < n and text[j] == "=":
            j += 1
            j = _skip_ws_and_path(text, j, bq_path, allow_multi_nl=True)
            if j >= n:
                return -1
            if text[j] == '"':
                ci = bisect_right(dq_positions, j)
                if ci >= len(dq_positions):
                    return -1
                j = dq_positions[ci] + 1
            elif text[j] == "'":
                ci = bisect_right(sq_positions, j)
                if ci >= len(sq_positions):
                    return -1
                j = sq_positions[ci] + 1
            else:
                vstart = j
                while j < n and text[j] not in " \t\r\n\"'=<>`":
                    j += 1
                if j == vstart:
                    return -1
        else:
            j = save
    return -1


def _parse_inline_dest_raw(
    text: str,
    paren_pos: int,
    unquoted_dest: dict[int, tuple[int, bool]],
    paren_title_close: dict[int, int],
    dq_positions: list[int],
    sq_positions: list[int],
    blank_p1: list[int],
    blank_p2: list[int],
    *,
    bq_path: _ContainerPath = (),
) -> tuple[int, int, bool, tuple[int, int, str, str] | None, int] | None:
    """Parse `(dest [title])` aligned with CommonMark §6.3 / pulldown-cmark 0.13.6 in O(log n)."""
    n = len(text)
    if paren_pos >= n or text[paren_pos] != "(":
        return None
    i = _skip_ws_and_path(text, paren_pos + 1, bq_path, allow_multi_nl=False)
    if i >= n:
        return None
    if text[i] == ")":
        return i, i, False, None, i

    dest_angle = False
    if text[i] == "<":
        dest_angle = True
        dest_start = i + 1
        j = dest_start
        while j < n and text[j] not in (">", "\r", "\n", "<"):
            if text[j] == "\\" and j + 1 < n and text[j + 1] in _ASCII_PUNCT:
                j += 2
                continue
            j += 1
        if j >= n or text[j] != ">":
            return None
        dest_end = j
        i = j + 1
    else:
        dest_start = i
        entry = unquoted_dest.get(dest_start)
        if entry is None:
            return None
        dest_end, closed_by_paren = entry
        if closed_by_paren:
            return dest_start, dest_end, False, None, dest_end
        i = dest_end

    ws_start = i
    i = _skip_ws_and_path(text, i, bq_path, allow_multi_nl=False)
    if i >= n:
        return None
    if text[i] == ")":
        return dest_start, dest_end, dest_angle, None, i

    # Optional title; pulldown-cmark 0.13.6 also accepts empty angle dest `<>"title"`
    if i == ws_start and not (dest_angle and dest_end == dest_start):
        return None
    if text[i] not in ('"', "'", "("):
        return None
    oq = text[i]
    cq = ")" if oq == "(" else oq
    t_start = i + 1
    if oq == "(":
        close_t = paren_title_close.get(i, -1)
    elif oq == '"':
        pos_idx = bisect_left(dq_positions, t_start)
        close_t = dq_positions[pos_idx] if pos_idx < len(dq_positions) else -1
    else:
        pos_idx = bisect_left(sq_positions, t_start)
        close_t = sq_positions[pos_idx] if pos_idx < len(sq_positions) else -1
    if close_t == -1 or _has_blank_line_in(blank_p1, blank_p2, i, close_t):
        return None
    t_end = close_t
    j = _skip_ws_and_path(text, close_t + 1, bq_path, allow_multi_nl=False)
    if j >= n or text[j] != ")":
        return None
    return dest_start, dest_end, dest_angle, (t_start, t_end, oq, cq), j


@dataclass(slots=True)
class _InlineIndex:
    bt_index: dict[int, list[int]]
    bracket_map: dict[int, int]
    blank_p1: list[int]
    blank_p2: list[int]
    unquoted_dest: dict[int, tuple[int, bool]]
    paren_title_close: dict[int, int]
    dq_positions: list[int]
    sq_positions: list[int]
    forbidden_link_opens: set[int]
    html_cache: dict[str, int]


def _is_defined_ref_target(
    clean_target: str,
    defined_refs: dict[str, str] | frozenset[str],
    defined_refs_restored: dict[str, str] | set[str] | None = None,
    rewrite_raw=None,
) -> bool:
    if not _is_valid_ref_label(clean_target):
        return False
    if _normalize_ref_label(clean_target) in defined_refs:
        return True
    if defined_refs_restored and rewrite_raw is not None:
        restored = rewrite_raw(clean_target)
        if _is_valid_ref_label(restored) and _normalize_ref_label(restored) in defined_refs_restored:
            return True
    return False


def _build_inline_index(
    text: str,
    *,
    need_links: bool,
    defined_refs: dict[str, str] | frozenset[str] = (),
    bq_path: _ContainerPath = (),
    defined_refs_restored: dict[str, str] | set[str] | None = None,
    rewrite_raw=None,
) -> _InlineIndex:
    """Pre-index backticks, unquoted dests, titles, HTML, and brackets in O(n log n)."""
    n = len(text)
    bt_index = _index_backtick_runs(text) if "`" in text else {}
    blank_p1, blank_p2 = _index_blank_lines(text)
    html_cache: dict[str, int] = {}
    if not need_links or ("[" not in text and "<" not in text):
        return _InlineIndex(
            bt_index=bt_index,
            bracket_map={},
            blank_p1=blank_p1,
            blank_p2=blank_p2,
            unquoted_dest={},
            paren_title_close={},
            dq_positions=[],
            sq_positions=[],
            forbidden_link_opens=set(),
            html_cache=html_cache,
        )

    dq_positions: list[int] = []
    sq_positions: list[int] = []
    # For `(...)` titles: CommonMark §6.3 FORBIDS unescaped `(` inside `(...)` titles!
    # So each `(` maps to the next unescaped `)` ONLY if no unescaped `(` appears before it.
    paren_title_close: dict[int, int] = {}
    unquoted_dest: dict[int, tuple[int, bool]] = {}

    # Track unescaped quote positions and valid `(...)` title spans in one O(n) pass.
    pending_title_open = -1
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in _ASCII_PUNCT:
            i += 2
            continue
        if ch == '"':
            dq_positions.append(i)
        elif ch == "'":
            sq_positions.append(i)
        elif ch == "(":
            pending_title_open = i
        elif ch == ")":
            if pending_title_open != -1:
                paren_title_close[pending_title_open] = i
                pending_title_open = -1
        i += 1

    # Also build raw (unescaped-by-backslash) quote indices for HTML attributes (HTML has no `\` escapes).
    html_dq_positions: list[int] = [p for p, c in enumerate(text) if c == '"'] if '"' in text else []
    html_sq_positions: list[int] = [p for p, c in enumerate(text) if c == "'"] if "'" in text else []

    # Precompute valid unquoted destinations starting after `(` (CommonMark §6.3).
    if "(" in text:
        run_starts: list[tuple[int, int]] = []
        i = 0
        while i < n:
            if text[i] in (" ", "\t", "\r", "\n"):
                i += 1
                continue
            rstart = i
            while i < n and text[i] not in (" ", "\t", "\r", "\n"):
                if text[i] == "\\" and i + 1 < n and text[i + 1] in _ASCII_PUNCT:
                    i += 2
                    continue
                i += 1
            run_starts.append((rstart, i))

        dest_candidates: set[int] = set()
        for k in range(n):
            if text[k] == "(":
                p = _skip_ws_and_path(text, k + 1, bq_path, allow_multi_nl=False)
                if p < n and text[p] not in (")", "<", " ", "\t", "\r", "\n"):
                    dest_candidates.add(p)

        # Strictly O(n) reverse scan per whitespace-delimited run for every candidate start.
        cands_by_run: dict[int, set[int]] = {}
        run_starts_only = [rs for rs, _ in run_starts]
        for ds in dest_candidates:
            ridx = bisect_right(run_starts_only, ds) - 1
            if ridx >= 0 and ds < run_starts[ridx][1]:
                cands_by_run.setdefault(ridx, set()).add(ds)

        for ridx, cands in cands_by_run.items():
            rstart, rend = run_starts[ridx]
            # Collect non-escaped indices inside [rstart, rend) forward (O(run_len))
            tokens_in_run: list[tuple[int, str]] = []
            j = rstart
            while j < rend:
                ch = text[j]
                if ch == "\\" and j + 1 < rend and text[j + 1] in _ASCII_PUNCT:
                    tokens_in_run.append((j, "E"))
                    j += 2
                    continue
                tokens_in_run.append((j, ch if ch in ("(", ")") else "X"))
                j += 1
            rp_stack: list[int] = []
            earliest_unclosed_lp: int | None = None
            for idx_pos, tok in reversed(tokens_in_run):
                if tok == ")":
                    rp_stack.append(idx_pos)
                elif tok == "(":
                    if rp_stack:
                        rp_stack.pop()
                    else:
                        earliest_unclosed_lp = idx_pos
                if idx_pos in cands:
                    if rp_stack and (
                        earliest_unclosed_lp is None or rp_stack[-1] < earliest_unclosed_lp
                    ):
                        unquoted_dest[idx_pos] = (rp_stack[-1], True)
                    elif earliest_unclosed_lp is None:
                        unquoted_dest[idx_pos] = (rend, False)

    # Single O(n) bracket pass aligned with pulldown-cmark:
    # skips backtick spans, autolinks, inline HTML tags, and inner inline/ref image destinations!
    bracket_map: dict[int, int] = {}
    forbidden_link_opens: set[int] = set()
    if "[" in text:
        # Stack elements: [open_pos, is_image, has_inner_link]
        bstack: list[list] = []
        close_order: list[tuple[int, int, bool]] = []
        k = 0
        while k < n:
            ch = text[k]
            if ch == "\\" and k + 1 < n and text[k + 1] in _ASCII_PUNCT:
                k += 2
                continue
            if ch == "`":
                j = k + 1
                while j < n and text[j] == "`":
                    j += 1
                close = _find_closing_backticks_indexed(bt_index, j, j - k)
                if close != -1 and not _has_blank_line_in(blank_p1, blank_p2, j, close):
                    k = close + (j - k)
                else:
                    k = j
                continue
            if ch == "<":
                # Check autolink first
                j = k + 1
                while j < n and text[j] not in " \t\r\n<>":
                    j += 1
                if j < n and text[j] == ">" and j > k + 1:
                    inner_auto = text[k + 1 : j]
                    if _URI_AUTOLINK_RE.match(inner_auto) or _EMAIL_AUTOLINK_RE.match(inner_auto):
                        # Note: pulldown-cmark 0.13.6 parses `[... <autolink> ...](url "title")` as a single
                        # Tag::Link (does NOT forbid autolinks inside link labels), so keep bstack[-1][2] intact.
                        k = j + 1
                        continue
                # Check inline HTML tag/comment (skips `]` inside `<span title="]">`!)
                html_end = _skip_inline_html(
                    text,
                    k,
                    html_dq_positions,
                    html_sq_positions,
                    blank_p1,
                    blank_p2,
                    html_cache,
                    bq_path=bq_path,
                )
                if html_end != -1:
                    k = html_end
                    continue
            if ch == "[":
                is_img = _is_unescaped_bang(text, k)
                bstack.append([k, is_img, False])
            elif ch == "]" and bstack:
                open_pos, is_img, inner_link = bstack.pop()
                bracket_map[open_pos] = k
                close_order.append((open_pos, k, is_img))
                if inner_link:
                    if not is_img:
                        forbidden_link_opens.add(open_pos)
                    if bstack:
                        bstack[-1][2] = True
                after = k + 1
                if (
                    (is_img or not inner_link)
                    and after < n
                    and text[after] == "("
                    and not _has_blank_line_in(blank_p1, blank_p2, open_pos, k)
                ):
                    parsed = _parse_inline_dest_raw(
                        text,
                        after,
                        unquoted_dest,
                        paren_title_close,
                        dq_positions,
                        sq_positions,
                        blank_p1,
                        blank_p2,
                        bq_path=bq_path,
                    )
                    if parsed is not None:
                        if not is_img and bstack:
                            bstack[-1][2] = True
                        # Skip `(dest [title])` payload so `]`/`[`/`"[a](b)"` inside URL/title
                        # cannot close outer brackets or create fake inner links!
                        k = parsed[4] + 1
                        continue
                # Consume `[ref]` of a defined full/collapsed reference image or link (`![alt][ref]`,
                # `[label][ref]`, `[label][]`) so `[ref]` cannot pair with a trailing `(url)` or be
                # misclassified as a standalone inner link!
                if (
                    (is_img or not inner_link)
                    and (defined_refs or defined_refs_restored)
                    and after < n
                    and text[after] == "["
                    and not _has_blank_line_in(blank_p1, blank_p2, open_pos, k)
                ):
                    rend = _find_following_ref_label_end(
                        text, after, blank_p1, blank_p2, bq_path=bq_path
                    )
                    if rend != -1:
                        ref_raw = text[after + 1 : rend]
                        target = ref_raw if ref_raw else text[open_pos + 1 : k]
                        clean_target = _strip_path_continuation_lines(target, bq_path)
                        if _is_defined_ref_target(
                            clean_target, defined_refs, defined_refs_restored, rewrite_raw
                        ):
                            if not is_img and bstack:
                                bstack[-1][2] = True
                            k = rend + 1
                            continue
            k += 1

        # Second pass for defined full/collapsed/shortcut reference links inside outer `[...]`:
        if (defined_refs or defined_refs_restored) and close_order:
            ref_link_starts: list[int] = []
            for open_pos, close_pos, is_img in close_order:
                if is_img or open_pos in forbidden_link_opens:
                    continue
                if _has_blank_line_in(blank_p1, blank_p2, open_pos, close_pos):
                    continue
                after = close_pos + 1
                is_ref = False
                has_following_bracket = False
                if after < n and text[after] == "[":
                    ref_end = _find_following_ref_label_end(
                        text, after, blank_p1, blank_p2, bq_path=bq_path
                    )
                    if ref_end != -1:
                        has_following_bracket = True
                        ref_raw = text[after + 1 : ref_end]
                        target = ref_raw if ref_raw else text[open_pos + 1 : close_pos]
                        clean_target = _strip_path_continuation_lines(target, bq_path)
                        if _is_defined_ref_target(
                            clean_target, defined_refs, defined_refs_restored, rewrite_raw
                        ):
                            is_ref = True
                if not is_ref and not has_following_bracket:
                    # CommonMark §6.7: shortcut ref link is forbidden if followed by valid `[...]` or `(...)`
                    has_valid_inline = (
                        after < n
                        and text[after] == "("
                        and _parse_inline_dest_raw(
                            text,
                            after,
                            unquoted_dest,
                            paren_title_close,
                            dq_positions,
                            sq_positions,
                            blank_p1,
                            blank_p2,
                            bq_path=bq_path,
                        )
                        is not None
                    )
                    if not has_valid_inline:
                        lbl = _strip_path_continuation_lines(
                            text[open_pos + 1 : close_pos], bq_path
                        )
                        if _is_defined_ref_target(
                            lbl, defined_refs, defined_refs_restored, rewrite_raw
                        ):
                            is_ref = True
                if is_ref:
                    ref_link_starts.append(open_pos)
            if ref_link_starts:
                ref_link_starts.sort()
                for open_pos, close_pos, is_img in close_order:
                    if is_img:
                        continue
                    ridx = bisect_left(ref_link_starts, open_pos + 1)
                    if ridx < len(ref_link_starts) and ref_link_starts[ridx] < close_pos:
                        forbidden_link_opens.add(open_pos)

    return _InlineIndex(
        bt_index=bt_index,
        bracket_map=bracket_map,
        blank_p1=blank_p1,
        blank_p2=blank_p2,
        unquoted_dest=unquoted_dest,
        paren_title_close=paren_title_close,
        dq_positions=dq_positions,
        sq_positions=sq_positions,
        forbidden_link_opens=forbidden_link_opens,
        html_cache=html_cache,
    )


def _rewrite_inline_extensions(
    text: str,
    *,
    inline_code: bool,
    links: bool,
    rewrite_raw,
    rewrite_label,
    restore_tokens: bool,
    defined_refs: dict[str, str] | frozenset[str] = (),
    bq_path: _ContainerPath = (),
    defined_refs_restored: dict[str, str] | set[str] | None = None,
    _depth: int = 0,
) -> str:
    """Rewrite opt-in inline code spans, autolinks, and inline/ref links inside a non-prose segment."""
    if not text or (not inline_code and not links):
        return text
    if "`" not in text and "[" not in text and "<" not in text:
        return text
    if _depth >= _MAX_INLINE_DEPTH:
        if links:
            return rewrite_raw(text)
        if not inline_code or "`" not in text:
            return text
        # Flat non-recursive backtick-only fallback when links=False, inline_code=True
        bt_fb = _index_backtick_runs(text)
        bp1_fb, bp2_fb = _index_blank_lines(text)
        out_fb: list[str] = []
        i_fb = 0
        n_fb = len(text)
        while i_fb < n_fb:
            c_fb = text[i_fb]
            if c_fb == "\\" and i_fb + 1 < n_fb and text[i_fb + 1] in _ASCII_PUNCT:
                out_fb.append(text[i_fb : i_fb + 2])
                i_fb += 2
                continue
            if c_fb == "`":
                j_fb = i_fb + 1
                while j_fb < n_fb and text[j_fb] == "`":
                    j_fb += 1
                cnt_fb = j_fb - i_fb
                cl_fb = _find_closing_backticks_indexed(bt_fb, j_fb, cnt_fb)
                if cl_fb != -1 and not _has_blank_line_in(bp1_fb, bp2_fb, j_fb, cl_fb):
                    inner_fb = text[j_fb:cl_fb]
                    if (
                        len(inner_fb) >= 2
                        and inner_fb[0] == " "
                        and inner_fb[-1] == " "
                        and inner_fb.strip(" ")
                    ):
                        upd_fb = " " + rewrite_raw(inner_fb[1:-1]) + " "
                    else:
                        upd_fb = rewrite_raw(inner_fb)
                    out_fb.append(text[i_fb:j_fb] + upd_fb + text[cl_fb : cl_fb + cnt_fb])
                    i_fb = cl_fb + cnt_fb
                    continue
                out_fb.append(text[i_fb:j_fb])
                i_fb = j_fb
                continue
            out_fb.append(c_fb)
            i_fb += 1
        return "".join(out_fb)

    index = _build_inline_index(
        text,
        need_links=(links or inline_code),
        defined_refs=defined_refs,
        bq_path=bq_path,
        defined_refs_restored=defined_refs_restored if restore_tokens else None,
        rewrite_raw=rewrite_raw if restore_tokens else None,
    )
    html_dq = [p for p, c in enumerate(text) if c == '"'] if "<" in text and '"' in text else []
    html_sq = [p for p, c in enumerate(text) if c == "'"] if "<" in text and "'" in text else []
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in _ASCII_PUNCT:
            out.append(text[i : i + 2])
            i += 2
            continue
        if ch == "`":
            j = i + 1
            while j < n and text[j] == "`":
                j += 1
            count = j - i
            close = _find_closing_backticks_indexed(index.bt_index, j, count)
            if close != -1 and not _has_blank_line_in(index.blank_p1, index.blank_p2, j, close):
                inner = text[j:close]
                if inline_code:
                    if (
                        len(inner) >= 2
                        and inner[0] == " "
                        and inner[-1] == " "
                        and inner.strip(" ")
                    ):
                        updated = " " + rewrite_raw(inner[1:-1]) + " "
                    else:
                        updated = rewrite_raw(inner)
                    out.append(text[i:j] + updated + text[close : close + count])
                else:
                    out.append(text[i : close + count])
                i = close + count
                continue
            out.append(text[i:j])
            i = j
            continue
        if ch == "<":
            j = i + 1
            while j < n and text[j] not in " \t\r\n<>":
                j += 1
            if j < n and text[j] == ">" and j > i + 1:
                inner = text[i + 1 : j]
                is_valid_autolink = bool(
                    _URI_AUTOLINK_RE.match(inner) or _EMAIL_AUTOLINK_RE.match(inner)
                )
                if is_valid_autolink:
                    if links:
                        updated = rewrite_raw(inner)
                        out.append("<" + updated + ">")
                    else:
                        out.append(text[i : j + 1])
                    i = j + 1
                    continue
                if links and restore_tokens:
                    updated = rewrite_raw(inner)
                    if updated != inner:
                        out.append("<" + updated + ">")
                        i = j + 1
                        continue
            html_end = _skip_inline_html(
                text,
                i,
                html_dq,
                html_sq,
                index.blank_p1,
                index.blank_p2,
                index.html_cache,
                bq_path=bq_path,
            )
            if html_end != -1:
                out.append(text[i:html_end])
                i = html_end
                continue
        if ch == "[" or (ch == "!" and i + 1 < n and text[i + 1] == "["):
            bang = "!" if ch == "!" else ""
            bracket_start = i + len(bang)
            bracket_end = index.bracket_map.get(bracket_start, -1)
            if bracket_end != -1 and (
                bang == "!" or bracket_start not in index.forbidden_link_opens
            ):
                label_raw = text[bracket_start + 1 : bracket_end]
                after = bracket_end + 1
                # 1. Inline link / image `[label](dest [title])`
                if (
                    after < n
                    and text[after] == "("
                    and not _has_blank_line_in(
                        index.blank_p1, index.blank_p2, bracket_start, bracket_end
                    )
                ):
                    parsed = _parse_inline_dest_raw(
                        text,
                        after,
                        index.unquoted_dest,
                        index.paren_title_close,
                        index.dq_positions,
                        index.sq_positions,
                        index.blank_p1,
                        index.blank_p2,
                        bq_path=bq_path,
                    )
                    if parsed is not None:
                        dest_start, dest_end, _dest_angle, title_span, close_paren = parsed
                        if links:
                            new_label = rewrite_label(label_raw, _depth + 1, is_image=(bang == "!"))
                        elif inline_code:
                            new_label = _rewrite_inline_extensions(
                                label_raw,
                                inline_code=True,
                                links=False,
                                rewrite_raw=rewrite_raw,
                                rewrite_label=rewrite_label,
                                restore_tokens=restore_tokens,
                                defined_refs=defined_refs,
                                bq_path=bq_path,
                                defined_refs_restored=defined_refs_restored,
                                _depth=_depth + 1,
                            )
                        else:
                            new_label = label_raw
                        if links:
                            dest_text = text[dest_start:dest_end]
                            new_dest = rewrite_raw(dest_text) if dest_text else dest_text
                            parts: list[str] = [text[after:dest_start], new_dest]
                            if title_span is not None:
                                t_start, t_end, _oq, _cq = title_span
                                parts.append(text[dest_end:t_start])
                                parts.append(rewrite_raw(text[t_start:t_end]))
                                parts.append(text[t_end : close_paren + 1])
                            else:
                                parts.append(text[dest_end : close_paren + 1])
                            out.append(f"{bang}[{new_label}]" + "".join(parts))
                        else:
                            out.append(f"{bang}[{new_label}]" + text[after : close_paren + 1])
                        i = close_paren + 1
                        continue
                # 2. Full `[label][ref]` or collapsed `[label][]` reference link
                has_following_bracket = False
                if (
                    (defined_refs or (restore_tokens and defined_refs_restored))
                    and after < n
                    and text[after] == "["
                    and not _has_blank_line_in(
                        index.blank_p1, index.blank_p2, bracket_start, bracket_end
                    )
                ):
                    ref_end = _find_following_ref_label_end(
                        text, after, index.blank_p1, index.blank_p2, bq_path=bq_path
                    )
                    if ref_end != -1:
                        has_following_bracket = True
                        ref_raw = text[after + 1 : ref_end]
                        target = ref_raw if ref_raw else label_raw
                        clean_target = _strip_path_continuation_lines(target, bq_path)
                        if _is_defined_ref_target(
                            clean_target,
                            defined_refs,
                            defined_refs_restored if restore_tokens else None,
                            rewrite_raw if restore_tokens else None,
                        ):
                            if links:
                                if ref_raw:
                                    new_label = rewrite_label(label_raw, _depth + 1, is_image=(bang == "!"))
                                    new_ref = rewrite_raw(ref_raw)
                                    out.append(f"{bang}[{new_label}][{new_ref}]")
                                else:
                                    new_label = rewrite_raw(label_raw)
                                    out.append(f"{bang}[{new_label}][]")
                            elif inline_code and ref_raw:
                                # Full `[label][ref]`: label is display-only so rewriting inline code keeps `[ref]` intact.
                                # Collapsed `[label][]`: label IS the ref key, so leave untouched when links=False.
                                new_label = _rewrite_inline_extensions(
                                    label_raw,
                                    inline_code=True,
                                    links=False,
                                    rewrite_raw=rewrite_raw,
                                    rewrite_label=rewrite_label,
                                    restore_tokens=restore_tokens,
                                    defined_refs=defined_refs,
                                    bq_path=bq_path,
                                    defined_refs_restored=defined_refs_restored,
                                    _depth=_depth + 1,
                                )
                                out.append(f"{bang}[{new_label}]" + text[after : ref_end + 1])
                            else:
                                out.append(f"{bang}[{label_raw}]" + text[after : ref_end + 1])
                            i = ref_end + 1
                            continue
                # 3. Shortcut reference link `[label]` (CommonMark §6.7: forbidden if followed by valid `[...]`)
                clean_shortcut = _strip_path_continuation_lines(label_raw, bq_path)
                if (
                    (defined_refs or (restore_tokens and defined_refs_restored))
                    and not has_following_bracket
                    and not _has_blank_line_in(
                        index.blank_p1, index.blank_p2, bracket_start, bracket_end
                    )
                    and _is_defined_ref_target(
                        clean_shortcut,
                        defined_refs,
                        defined_refs_restored if restore_tokens else None,
                        rewrite_raw if restore_tokens else None,
                    )
                ):
                    if links:
                        new_label = rewrite_raw(label_raw)
                        out.append(f"{bang}[{new_label}]")
                    else:
                        # Shortcut `[label]` IS the ref key; mutating it when links=False would break the link.
                        out.append(f"{bang}[{label_raw}]")
                    i = bracket_end + 1
                    continue
        out.append(ch)
        i += 1
    return "".join(out)


# ---------------------------------------------------------------------------
# Block-level helpers for Gaps (Fences, Indented Code, HTML Blocks, Ref Defs, GFM Tables)
# ---------------------------------------------------------------------------


def _visual_indent(text: str, start_col: int = 0, pos: int = 0) -> int:
    col = start_col
    n = len(text)
    i = pos
    while i < n:
        ch = text[i]
        if ch == " ":
            col += 1
        elif ch == "\t":
            col += 4 - (col % 4)
        else:
            break
        i += 1
    return col - start_col


def _advance_visual_cols(
    line: str, pos: int, target_cols: int, start_col: int = 0, extra_indent: int = 0
) -> tuple[int, int, int]:
    """Advance `pos` across `line` until visual indent reaches >= `target_cols` (zero-slice)."""
    col = start_col
    acc = extra_indent
    i = pos
    n = len(line)
    while i < n and acc < target_cols:
        ch = line[i]
        if ch == " ":
            acc += 1
            col += 1
            i += 1
        elif ch == "\t":
            step = 4 - (col % 4)
            acc += step
            col += step
            i += 1
        else:
            break
    return i, col, max(0, acc - target_cols)


def _strip_bq_prefix_at(
    line: str,
    pos: int = 0,
    *,
    max_depth: int | None = None,
    start_col: int = 0,
    initial_extra: int = 0,
) -> tuple[int, int, int, int]:
    """Zero-slice CommonMark §2.2/§5.1 blockquote stripper from `pos`.

    Returns `(new_pos, depth, extra_indent, col_after)`.
    """
    i = pos
    n = len(line)
    depth = 0
    col = start_col
    extra_indent = initial_extra
    while i < n and (max_depth is None or depth < max_depth):
        j = i
        c = col
        spaces = 0
        while j < n and line[j] in (" ", "\t"):
            step = 1 if line[j] == " " else (4 - (c % 4))
            if extra_indent + spaces + step > 3:
                break
            spaces += step
            c += step
            j += 1
        if j < n and line[j] == ">" and extra_indent + spaces <= 3:
            j += 1
            c += 1
            if j < n and line[j] == " ":
                j += 1
                c += 1
                extra_indent = 0
            elif j < n and line[j] == "\t":
                # CommonMark §2.2: tab expands to tab stop; 1 column is consumed as optional space after `>`.
                tab_w = 4 - (c % 4)
                c += tab_w
                j += 1
                extra_indent = tab_w - 1
                depth += 1
                i = j
                col = c
                continue
            else:
                extra_indent = 0
            depth += 1
            i = j
            col = c
        else:
            break
    return i, depth, extra_indent, col


def _strip_bq_prefix_cols(
    line: str, *, max_depth: int | None = None, start_col: int = 0, initial_extra: int = 0
) -> tuple[str, str, int, int, int]:
    """Strip CommonMark §2.2/§5.1 blockquote markers, returning (prefix, rest, depth, extra_indent, col_after)."""
    end_pos, depth, extra_indent, col = _strip_bq_prefix_at(
        line, 0, max_depth=max_depth, start_col=start_col, initial_extra=initial_extra
    )
    return line[:end_pos], line[end_pos:], depth, extra_indent, col


def _strip_bq_prefix(line: str) -> tuple[str, str, int]:
    """Strip leading CommonMark blockquote markers, returning (prefix, rest, depth)."""
    prefix, rest, depth, _, _ = _strip_bq_prefix_cols(line)
    return prefix, rest, depth


def _rstripped_end(text: str, pos: int = 0) -> int:
    end = len(text)
    while end > pos and text[end - 1] in (" ", "\t"):
        end -= 1
    return end


def _is_para_interrupting_list(
    rest: str, ind: int, max_indent: int, *, pos: int = 0, rstripped_end: int | None = None
) -> bool:
    """CommonMark §5.2: bullet or `1.`/`1)` list marker with non-empty content interrupts a paragraph (zero-slice)."""
    if ind > max_indent:
        return False
    lm = _LIST_MARKER_RE.match(rest, pos)
    if not lm:
        return False
    rend = _rstripped_end(rest, pos) if rstripped_end is None else rstripped_end
    if lm.end() >= rend:
        return False
    m_start = lm.end(1)
    m_end = lm.end()
    while m_end > m_start and rest[m_end - 1] in (" ", "\t"):
        m_end -= 1
    mlen = m_end - m_start
    if mlen == 1:
        return rest[m_start] in ("-", "+", "*")
    if mlen == 2:
        return rest[m_start] == "1" and rest[m_start + 1] in (".", ")")
    return False


def _strip_nested_list_markers(
    rest: str,
    max_first_indent: int,
    *,
    start_col: int = 0,
    extra_indent: int = 0,
    in_para: bool = False,
    pos: int = 0,
) -> list[tuple[int, int, int, int, int, int, bool]]:
    """Iteratively peel same-line CommonMark §5.2 list markers (`- - ...`) in strictly O(len(rest)) time.

    Returns list of `(m_start, m_end, marker_ind, m_col_end, ws_after, content_indent, is_empty)`
    where `m_start`/`m_end` are offsets in `rest`, and `marker_ind`/`m_col_end`/`content_indent`
    are relative to the container's origin.
    """
    markers: list[tuple[int, int, int, int, int, int, bool]] = []
    n = len(rest)
    rend = _rstripped_end(rest, pos)
    cur_pos = pos
    cur_rel_col = extra_indent
    cur_abs_col = start_col
    first = True
    while cur_pos < n:
        lead_ind = _visual_indent(rest, start_col=cur_abs_col, pos=cur_pos)
        ind_here = (cur_rel_col + lead_ind) if first else lead_ind
        max_here = max_first_indent if first else 3
        if ind_here > max_here:
            break
        lm = _LIST_MARKER_RE.match(rest, cur_pos)
        if lm is None:
            break
        if first and in_para and not _is_para_interrupting_list(
            rest, ind_here, max_here, pos=cur_pos, rstripped_end=rend
        ):
            break
        m_lead_end = lm.end(1)
        m_end = lm.end()
        m_sym_end = m_end
        while m_sym_end > m_lead_end and rest[m_sym_end - 1] in (" ", "\t"):
            m_sym_end -= 1
        m_sym_len = m_sym_end - m_lead_end
        m_col_rel = cur_rel_col + lead_ind + m_sym_len
        m_abs_end = cur_abs_col + lead_ind + m_sym_len
        ws_after = _visual_indent(rest, start_col=m_abs_end, pos=m_sym_end)
        is_empty = m_end >= rend
        content_indent = (m_col_rel + 1) if (is_empty or ws_after >= 5) else (m_col_rel + ws_after)
        markers.append(
            (cur_pos, m_end, cur_rel_col + lead_ind, m_col_rel, ws_after, content_indent, is_empty)
        )
        cur_pos = m_end
        if is_empty or ws_after >= 5:
            break
        cur_rel_col = content_indent
        cur_abs_col = m_abs_end + ws_after
        first = False
    return markers


def _is_path_prefix(shorter: _ContainerPath, longer: _ContainerPath) -> bool:
    """Return True iff `shorter` is a CommonMark container-path prefix of `longer` (lazy continuation check)."""
    if len(shorter) > len(longer):
        return False
    for i, (sl, sd) in enumerate(shorter):
        ll, ld = longer[i]
        if sl != ll:
            return False
        if i == len(shorter) - 1:
            return sd <= ld
        if sd != ld:
            return False
    return True


def _path_default_prefix(path: _ContainerPath) -> str:
    return "".join((" " * lead) + ("> " * d) for lead, d in path)


def _strip_path_cols(
    line: str, path: _ContainerPath
) -> tuple[str, str, _ContainerPath, int, int, bool]:
    """Peel `path` step-by-step from `line` (zero intermediate slicing).

    Returns `(prefix, rest, matched_path, extra_indent, col_after, full_match)`.
    """
    if not path:
        return "", line, (), 0, 0, True
    n = len(line)
    rend = _rstripped_end(line, 0)
    pos = 0
    col = 0
    extra = 0
    matched: list[tuple[int, int]] = []
    for lead_cols, depth in path:
        if lead_cols > 0:
            if pos >= rend:
                return line[:pos], line[pos:], tuple(matched), extra, col, False
            if extra + _visual_indent(line, start_col=col, pos=pos) < lead_cols:
                return line[:pos], line[pos:], tuple(matched), extra, col, False
            pos, col, extra = _advance_visual_cols(
                line, pos, lead_cols, start_col=col, extra_indent=extra
            )
        new_pos, d, new_extra, new_col = _strip_bq_prefix_at(
            line, pos, max_depth=depth, start_col=col, initial_extra=extra
        )
        if d == 0:
            return line[:pos], line[pos:], tuple(matched), extra, col, False
        matched.append((lead_cols, d))
        pos, extra, col = new_pos, new_extra, new_col
        if d < depth:
            return line[:pos], line[pos:], tuple(matched), extra, col, False
    return line[:pos], line[pos:], path, extra, col, True


def _strip_container_bq_cols(
    line: str,
    list_indent: int,
    *,
    allow_list_marker: bool = False,
    in_para: bool = False,
    max_bq_depth: int | None = None,
) -> tuple[str, str, int, int, int, int]:
    """Strip top-level or list-nested blockquote markers (`> `, `  > `, `    > `, `- > `, `- - > `)."""
    if list_indent > 0 and _visual_indent(line) >= list_indent:
        lead_end, lead_col, lead_extra = _advance_visual_cols(line, 0, list_indent)
        end2, d2, ei2, col2 = _strip_bq_prefix_at(
            line, lead_end, max_depth=max_bq_depth, start_col=lead_col, initial_extra=lead_extra
        )
        if d2 > 0:
            return line[:end2], line[end2:], d2, ei2, col2, list_indent
    end1, depth, ei, col = _strip_bq_prefix_at(line, 0, max_depth=max_bq_depth)
    if depth > 0:
        return line[:end1], line[end1:], depth, ei, col, 0
    if allow_list_marker:
        markers = _strip_nested_list_markers(line, list_indent + 3, in_para=in_para)
        if markers:
            _, m_end, _, _, ws_after, content_ind, is_empty = markers[-1]
            if not is_empty and ws_after < 5:
                end3, d3, ei3, col3 = _strip_bq_prefix_at(
                    line, m_end, max_depth=max_bq_depth, start_col=content_ind
                )
                if d3 > 0:
                    return line[:end3], line[end3:], d3, ei3, col3, content_ind
    return "", line, 0, 0, 0, 0


def _stack_deepest_ci(stack: list[tuple[int, int, bool]], ind: int) -> int:
    """Return deepest `content_indent <= ind` in strictly increasing `stack` in O(log len(stack))."""
    if not stack:
        return 0
    idx = bisect_right(stack, ind, key=lambda item: item[1]) - 1
    return stack[idx][1] if idx >= 0 else 0


@dataclass(slots=True)
class _DocLineContext:
    paths: list[_ContainerPath]
    prefix_lens: list[int]
    extra_indents: list[int]
    cols_after: list[int]
    list_indents: list[int]
    top_list_indents: list[int]
    in_para: list[bool]
    open_para_paths: list[_ContainerPath | None]


def _compute_line_context(
    lines: list[tuple[str, str]],
    *,
    full_text: str | None = None,
    line_starts: list[int] | None = None,
) -> _DocLineContext:
    """Compute per-line CommonMark container path, list indent, and open-paragraph state in O(n log n)."""
    if full_text is None:
        full_text = "".join(b + e for b, e in lines)
    if line_starts is None:
        line_starts = []
        acc = 0
        for b, e in lines:
            line_starts.append(acc)
            acc += len(b) + len(e)

    paths_out: list[_ContainerPath] = []
    prefix_lens_out: list[int] = []
    extra_indents_out: list[int] = []
    cols_after_out: list[int] = []
    list_indents_out: list[int] = []
    top_list_indents_out: list[int] = []
    in_para_out: list[bool] = []
    open_para_paths_out: list[_ContainerPath | None] = []

    # Stack entries per container path: (marker_indent, content_indent, started_empty)
    container_stacks: dict[_ContainerPath, list[tuple[int, int, bool]]] = {}
    container_after_blank: dict[_ContainerPath, bool] = {}
    max_stack_depth = 0
    # Active block states:
    # fence_state: (path, f_char, f_len, f_ci)
    fence_state: tuple[_ContainerPath, str, int, int] | None = None
    # html_state: (path, h_type, h_ci)
    html_state: tuple[_ContainerPath, int, int] | None = None
    # ref_skip_until: (last_line_idx, path)
    ref_skip_until: tuple[int, _ContainerPath] | None = None
    open_para_path: _ContainerPath | None = None

    def _top_ci() -> int:
        st_top = container_stacks.get(())
        return st_top[-1][1] if st_top else 0

    def _drop_closed_containers(keep_path: _ContainerPath) -> None:
        nonlocal max_stack_depth
        dead = [p for p in container_stacks if p != keep_path and not _is_path_prefix(p, keep_path)]
        for p in dead:
            del container_stacks[p]
            container_after_blank.pop(p, None)
        if dead:
            max_stack_depth = max((len(p) for p in container_stacks), default=0)

    def _push_markers(
        path_key: _ContainerPath,
        markers: list[tuple[int, int, int, int, int, int, bool]],
    ) -> None:
        nonlocal max_stack_depth
        st = container_stacks.setdefault(path_key, [])
        if len(path_key) > max_stack_depth:
            max_stack_depth = len(path_key)
        for m_i, (_, _, m_ind, _, _, ci_m, emp_m) in enumerate(markers):
            if m_i == 0:
                while st and m_ind < st[-1][1]:
                    st.pop()
            st.append((m_ind, ci_m, emp_m))

    def _record(
        path: _ContainerPath,
        pref_len: int,
        extra_i: int,
        col_a: int,
        pre_ci: int,
        ends_para: bool,
        new_open_path: _ContainerPath | None,
    ) -> None:
        nonlocal open_para_path
        paths_out.append(path)
        prefix_lens_out.append(pref_len)
        extra_indents_out.append(extra_i)
        cols_after_out.append(col_a)
        list_indents_out.append(pre_ci)
        top_list_indents_out.append(_top_ci())
        in_para_out.append(ends_para)
        open_para_path = new_open_path
        open_para_paths_out.append(new_open_path)

    for li, (body, _) in enumerate(lines):
        # 0. Active multi-line link reference definition continuation
        if ref_skip_until is not None:
            r_end_li, r_path = ref_skip_until
            if li <= r_end_li:
                rp, _, _, rei, rcol, _ = _strip_path_cols(body, r_path)
                st_r = container_stacks.get(r_path, [])
                _record(r_path, len(rp), rei, rcol, st_r[-1][1] if st_r else 0, False, None)
                if li == r_end_li:
                    ref_skip_until = None
                continue
            ref_skip_until = None

        # 1. Check active fenced code block BEFORE uncapped container peeling
        if fence_state is not None:
            f_path, f_char, f_len, f_ci = fence_state
            fp, rf, _, eif, colf, fok = _strip_path_cols(body, f_path)
            f_blank = not rf.strip(" \t")
            f_ind = eif + _visual_indent(rf, start_col=colf)
            if fok and (f_blank or f_ci == 0 or f_ind >= f_ci):
                st_f = container_stacks.get(f_path, [])
                _record(f_path, len(fp), eif, colf, st_f[-1][1] if st_f else 0, False, None)
                if not f_blank and _is_fence_closer(body, f_path, f_char, f_len, f_ci):
                    fence_state = None
                container_after_blank[f_path] = f_blank
                continue
            fence_state = None

        # 2. Check active HTML block BEFORE uncapped container peeling
        if html_state is not None:
            h_path, h_type, h_ci = html_state
            hp, rh, _, eih, colh, hok = _strip_path_cols(body, h_path)
            h_blank = not rh.strip(" \t")
            h_ind = eih + _visual_indent(rh, start_col=colh)
            if hok and not (h_blank and h_type in (6, 7)) and (h_blank or h_ci == 0 or h_ind >= h_ci):
                st_h = container_stacks.get(h_path, [])
                _record(h_path, len(hp), eih, colh, st_h[-1][1] if st_h else 0, False, None)
                if not h_blank and _html_block_ends_on_line(h_type, rh):
                    html_state = None
                container_after_blank[h_path] = h_blank
                continue
            html_state = None

        # 3. Iteratively peel blockquote & list-nested blockquote containers (O(line_len + log D))
        n_body = len(body)
        rend_body = _rstripped_end(body, 0)
        path_parts: list[tuple[int, int]] = []
        pos = 0
        col = 0
        extra = 0
        cached_lm: list[tuple[int, int, int, int, int, int, bool]] | None = None
        cached_lm_pos = -1

        while pos < rend_body:
            cur_p_key: _ContainerPath | None = (
                tuple(path_parts) if len(path_parts) <= max_stack_depth else None
            )
            cur_st = container_stacks.get(cur_p_key) if cur_p_key is not None else None
            cur_ind = extra + _visual_indent(body, start_col=col, pos=pos)

            # 3a. List-nested blockquote inside an active list stack at this container level
            if cur_st:
                cand_ci = _stack_deepest_ci(cur_st, cur_ind)
                if cand_ci > 0:
                    l_pos, l_col, l_extra = _advance_visual_cols(
                        body, pos, cand_ci, start_col=col, extra_indent=extra
                    )
                    end_b, d_b, ei_b, col_b = _strip_bq_prefix_at(
                        body, l_pos, start_col=l_col, initial_extra=l_extra
                    )
                    if d_b > 0:
                        while cur_st and cur_st[-1][1] > cand_ci:
                            cur_st.pop()
                        path_parts.append((cand_ci, d_b))
                        pos, extra, col = end_b, ei_b, col_b
                        cached_lm = None
                        continue

            # 3b. Direct blockquote `>` at this container level (peel 1 `>` at a time so nested list stacks pop!)
            if cur_ind <= 3:
                end_b, d_b, ei_b, col_b = _strip_bq_prefix_at(
                    body, pos, max_depth=1, start_col=col, initial_extra=extra
                )
                if d_b > 0:
                    if cur_st:
                        while cur_st and cur_ind < cur_st[-1][1]:
                            cur_st.pop()
                    if path_parts and path_parts[-1][0] == 0:
                        path_parts[-1] = (0, path_parts[-1][1] + d_b)
                    else:
                        path_parts.append((0, d_b))
                    pos, extra, col = end_b, ei_b, col_b
                    cached_lm = None
                    continue

            # 3c. Same-line list marker(s) followed by blockquote (`- > ...`, `> - > ...`, `- - > ...`)
            cur_ci_here = cur_st[-1][1] if cur_st else 0
            if cur_st and (
                container_after_blank.get(cur_p_key or (), False)
                or open_para_path is None
                or not _is_path_prefix(cur_p_key or (), open_para_path)
            ):
                cur_ci_here = _stack_deepest_ci(cur_st, cur_ind)
            in_p_here = (
                open_para_path is not None
                and cur_p_key is not None
                and _is_path_prefix(cur_p_key, open_para_path)
            )
            if cur_ind <= cur_ci_here + 3:
                lm_try = _strip_nested_list_markers(
                    body,
                    cur_ci_here + 3,
                    start_col=col,
                    extra_indent=extra,
                    in_para=in_p_here,
                    pos=pos,
                )
                if lm_try:
                    _, m_end, _, _, ws_a, ci_last, emp_last = lm_try[-1]
                    if not emp_last and ws_a < 5:
                        after_col = col + ci_last - extra
                        end_b3, d_b3, ei_b3, col_b3 = _strip_bq_prefix_at(
                            body, m_end, start_col=after_col
                        )
                        if d_b3 > 0:
                            owner_key = tuple(path_parts)
                            _push_markers(owner_key, lm_try)
                            container_after_blank[owner_key] = False
                            path_parts.append((ci_last, d_b3))
                            pos, extra, col = end_b3, ei_b3, col_b3
                            cached_lm = None
                            continue
                cached_lm = lm_try
                cached_lm_pos = pos
            break

        cur_path: _ContainerPath = tuple(path_parts)
        is_blank = pos >= rend_body
        rest = body[pos:]
        ind = extra + _visual_indent(body, start_col=col, pos=pos)

        # 4. Blank line inside `cur_path`
        if is_blank:
            _drop_closed_containers(cur_path)
            stack = container_stacks.get(cur_path)
            if stack and stack[-1][2]:
                stack.pop()
            pre_ci = stack[-1][1] if stack else 0
            container_after_blank[cur_path] = True
            _record(cur_path, pos, extra, col, pre_ci, False, None)
            continue

        # 5. Check lazy paragraph continuation (`cur_path` strictly shallower than `open_para_path`)
        is_lazy_bq = (
            open_para_path is not None
            and cur_path != open_para_path
            and _is_path_prefix(cur_path, open_para_path)
        )
        if is_lazy_bq:
            stack = container_stacks.get(cur_path, [])
            tmp_ci = _stack_deepest_ci(stack, ind)
            r_s = rest.lstrip(" \t")
            is_para_interrupter = (
                _match_fence_opener_from_rest(
                    rest, tmp_ci, col_after=col, extra_ind=extra, in_para=True
                )
                is not None
                or (ind <= tmp_ci + 3 and _ATX_HEADING_BODY_RE.match(r_s) is not None)
                or (ind <= tmp_ci + 3 and _THEMATIC_BREAK_BODY_RE.match(r_s) is not None)
                or (
                    1
                    <= _match_html_block_start(
                        rest, max_indent=tmp_ci + 3, start_col=col, extra_indent=extra
                    )
                    <= 6
                )
                or _is_para_interrupting_list(body, ind, tmp_ci + 3, pos=pos, rstripped_end=rend_body)
            )
            if not is_para_interrupter:
                # Lazily continues `open_para_path` without popping list items or closing open paragraph!
                pre_ci = stack[-1][1] if stack else 0
                container_after_blank[cur_path] = False
                _record(cur_path, pos, extra, col, pre_ci, True, open_para_path)
                continue

        # 6. Non-lazy line at `cur_path`: drop any closed sibling/deeper containers
        _drop_closed_containers(cur_path)
        stack = container_stacks.setdefault(cur_path, [])
        if len(cur_path) > max_stack_depth:
            max_stack_depth = len(cur_path)
        after_blank = container_after_blank.get(cur_path, False)
        in_para = open_para_path is not None and cur_path == open_para_path

        # Pop dedented list containers whenever `after_blank` or `not in_para`, or on non-lazy block interrupters
        if after_blank or not in_para:
            while stack and ind < stack[-1][1]:
                stack.pop()
        elif stack and ind < stack[-1][1]:
            tmp_ci = _stack_deepest_ci(stack, ind)
            r_s = rest.lstrip(" \t")
            is_nonlazy_block = (
                _match_fence_opener_from_rest(
                    rest, tmp_ci, col_after=col, extra_ind=extra, in_para=True
                )
                is not None
                or (ind <= tmp_ci + 3 and _ATX_HEADING_BODY_RE.match(r_s) is not None)
                or (ind <= tmp_ci + 3 and _THEMATIC_BREAK_BODY_RE.match(r_s) is not None)
                or (
                    1
                    <= _match_html_block_start(
                        rest, max_indent=tmp_ci + 3, start_col=col, extra_indent=extra
                    )
                    <= 6
                )
            )
            if is_nonlazy_block:
                while stack and ind < stack[-1][1]:
                    stack.pop()
                in_para = False

        cur_ci = stack[-1][1] if stack else 0
        r_stripped = rest.lstrip(" \t")

        # 6a. Setext underline (only when `in_para` at exact `cur_path`)
        if in_para and cur_ci <= ind <= cur_ci + 3 and _SETEXT_UNDERLINE_BODY_RE.match(r_stripped):
            container_after_blank[cur_path] = False
            _record(cur_path, pos, extra, col, cur_ci, False, None)
            continue

        # 6b. Direct ATX heading or thematic break
        if ind <= cur_ci + 3 and (
            _ATX_HEADING_BODY_RE.match(r_stripped) is not None
            or _THEMATIC_BREAK_BODY_RE.match(r_stripped) is not None
        ):
            container_after_blank[cur_path] = False
            _record(cur_path, pos, extra, col, cur_ci, False, None)
            continue

        # 6c. Direct fence opener
        if ind <= cur_ci + 3:
            f_direct = _check_fence_chars(r_stripped)
            if f_direct is not None:
                f_ci = cur_ci if (cur_ci > 0 and ind >= cur_ci) else 0
                fence_state = (cur_path, f_direct[0], f_direct[1], f_ci)
                container_after_blank[cur_path] = False
                _record(cur_path, pos, extra, col, cur_ci, False, None)
                continue

        # 6d. Direct HTML block opener (Types 1-6 always; Type 7 only when `not in_para`)
        ht = _match_html_block_start(
            rest, max_indent=cur_ci + 3, start_col=col, extra_indent=extra
        )
        if ht and (ht <= 6 or not in_para):
            h_ci = cur_ci if (cur_ci > 0 and ind >= cur_ci) else 0
            if not _html_block_ends_on_line(ht, rest):
                html_state = (cur_path, ht, h_ci)
            container_after_blank[cur_path] = False
            _record(cur_path, pos, extra, col, cur_ci, False, None)
            continue

        # 6e. Direct link reference definition (only when `not in_para` and starts with `[`)
        if not in_para and ind <= cur_ci + 3 and r_stripped.startswith("["):
            ref_d = _parse_ref_def_at(
                full_text,
                line_starts[li],
                bq_path=cur_path,
                max_leading_spaces=cur_ci + 3,
                allow_list_prefix=False,
                prefix_info=(pos, extra, col),
            )
            if ref_d is not None:
                if stack and stack[-1][2]:
                    stack[-1] = (stack[-1][0], stack[-1][1], False)
                end_li = bisect_right(line_starts, ref_d.end_pos - 1) - 1
                if end_li > li:
                    ref_skip_until = (end_li, cur_path)
                container_after_blank[cur_path] = False
                _record(cur_path, pos, extra, col, cur_ci, False, None)
                continue

        # 6f. List marker(s) iteratively (`- `, `- - `, etc.; reuse cached_lm when at same pos!)
        if ind <= cur_ci + 3:
            if cached_lm is not None and cached_lm_pos == pos:
                l_markers = cached_lm
            else:
                l_markers = _strip_nested_list_markers(
                    body, cur_ci + 3, start_col=col, extra_indent=extra, in_para=in_para, pos=pos
                )
            if l_markers:
                _push_markers(cur_path, l_markers)
                _, last_end, _, _, last_ws, content_indent, is_empty_item = l_markers[-1]
                container_after_blank[cur_path] = False
                if not is_empty_item and last_ws < 5:
                    after_col = col + content_indent - extra
                    after_ind = _visual_indent(body, start_col=after_col, pos=last_end)
                    rest_after = body[last_end:]
                    after_s = rest_after.lstrip(" \t")
                    # List-first-line fence (`- ```py`, `- - ```py`)
                    if after_ind <= 3:
                        f_list = _check_fence_chars(after_s)
                        if f_list is not None:
                            fence_state = (cur_path, f_list[0], f_list[1], content_indent)
                            _record(cur_path, pos, extra, col, cur_ci, False, None)
                            continue
                    # List-first-line ATX heading (`- # Heading`) or thematic break (`- ---`)
                    if after_ind <= 3 and (
                        _ATX_HEADING_BODY_RE.match(after_s) is not None
                        or _THEMATIC_BREAK_BODY_RE.match(after_s) is not None
                    ):
                        _record(cur_path, pos, extra, col, cur_ci, False, None)
                        continue
                    # List-first-line HTML block (`- <div>`, `- <span>`: new list item has NO open para!)
                    ht_l = _match_html_block_start(rest_after, max_indent=3, start_col=after_col)
                    if ht_l:
                        if not _html_block_ends_on_line(ht_l, rest_after):
                            html_state = (cur_path, ht_l, content_indent)
                        _record(cur_path, pos, extra, col, cur_ci, False, None)
                        continue
                    # List-first-line link reference definition (`- [r1]: https://...`)
                    if after_ind <= 3 and after_s.startswith("["):
                        ref_l = _parse_ref_def_at(
                            full_text,
                            line_starts[li],
                            bq_path=cur_path,
                            max_leading_spaces=cur_ci + 3,
                            allow_list_prefix=True,
                            prefix_info=(pos, extra, col),
                        )
                        if ref_l is not None:
                            end_li = bisect_right(line_starts, ref_l.end_pos - 1) - 1
                            if end_li > li:
                                ref_skip_until = (end_li, cur_path)
                            _record(cur_path, pos, extra, col, cur_ci, False, None)
                            continue
                ends_p = not is_empty_item and last_ws < 5
                _record(cur_path, pos, extra, col, cur_ci, ends_p, cur_path if ends_p else None)
                continue

        # 6g. Plain paragraph line or indented code block
        if stack and stack[-1][2]:
            stack[-1] = (stack[-1][0], stack[-1][1], False)
        container_after_blank[cur_path] = False
        ends_p = in_para or ind < cur_ci + 4
        _record(cur_path, pos, extra, col, cur_ci, ends_p, cur_path if ends_p else None)

    return _DocLineContext(
        paths=paths_out,
        prefix_lens=prefix_lens_out,
        extra_indents=extra_indents_out,
        cols_after=cols_after_out,
        list_indents=list_indents_out,
        top_list_indents=top_list_indents_out,
        in_para=in_para_out,
        open_para_paths=open_para_paths_out,
    )


@dataclass(frozen=True, slots=True)
class _ParsedRefDef:
    end_pos: int
    label_start: int
    label_end: int
    dest_start: int
    dest_end: int
    title_start: int | None
    title_end: int | None
    raw_label: str
    norm_label: str


def _match_path_at_cont(text: str, pos: int, bq_path: _ContainerPath) -> int:
    """Match a ref-def continuation line at `pos`: allows lazy prefixes of `bq_path`, rejects deeper `>`."""
    eol_s, _ = _line_eol_end(text, pos)
    line = text[pos:eol_s]
    pref, rest, _, extra, col, _ = _strip_path_cols(line, bq_path)
    # Reject if another `>` follows beyond `bq_path`
    _, d_extra, _, _ = _strip_bq_prefix_at(rest, 0, max_depth=1, start_col=col, initial_extra=extra)
    if d_extra > 0:
        return -1
    return pos + len(pref)


def _line_eol_end(text: str, pos: int) -> tuple[int, int]:
    """Return (eol_start, next_line_start) from `pos`."""
    n = len(text)
    i = pos
    while i < n and text[i] not in ("\r", "\n"):
        i += 1
    if i >= n:
        return n, n
    if text[i] == "\r" and i + 1 < n and text[i + 1] == "\n":
        return i, i + 2
    return i, i + 1


def _strip_path_continuation_lines(text: str, bq_path: _ContainerPath) -> str:
    """Strip container `>` markers for `bq_path` from continuation lines (lines 1..k) of a multi-line span."""
    if not bq_path or ("\n" not in text and "\r" not in text):
        return text
    lines = _split_lines(text)
    if len(lines) <= 1:
        return text
    parts = [lines[0][0] + lines[0][1]]
    for lb, le in lines[1:]:
        _, rest, matched, _, _, _ = _strip_path_cols(lb, bq_path)
        parts.append((rest if matched else lb) + le)
    return "".join(parts)


def _rewrite_bq_continuation_span(
    text: str,
    rewrite_fn,
    bq_path: _ContainerPath,
    *,
    bq_prefix: str = "",
    per_line: bool = False,
    span_veiler: _Pseudonymizer | None = None,
    edit: EditText | None = None,
    restore_tokens: bool = False,
    token_mode: TokenMode = "key",
) -> str:
    """Rewrite a span inside a blockquote container path without corrupting continuation `> ` or lazy lines."""
    if not bq_path:
        return rewrite_fn(text)
    default_bp = bq_prefix if bq_prefix else _path_default_prefix(bq_path)
    if "\n" not in text and "\r" not in text:
        rewritten = rewrite_fn(text)
        if rewritten == text or ("\n" not in rewritten and "\r" not in rewritten):
            return rewritten
        # Restore multi-line expansion (e.g. PEM secret unveiled from a 1-line token inside blockquote)
        rlines = _split_lines(rewritten)
        if len(rlines) <= 1:
            return rewritten
        return rlines[0][0] + rlines[0][1] + "".join(default_bp + b + e for b, e in rlines[1:])
    lines = _split_lines(text)
    if len(lines) <= 1:
        return rewrite_fn(text)
    cont_prefixes: list[str] = []
    stripped_parts: list[str] = [lines[0][0]]
    eols: list[str] = [lines[0][1]]
    for lb, le in lines[1:]:
        bp, rest, matched, _, _, _ = _strip_path_cols(lb, bq_path)
        if not matched:
            bp, rest = "", lb
        cont_prefixes.append(bp)
        stripped_parts.append(rest)
        eols.append(le)
    if per_line:
        out_pl: list[str] = [rewrite_fn(stripped_parts[0]) + eols[0]]
        for idx, part in enumerate(stripped_parts[1:]):
            out_pl.append(cont_prefixes[idx] + rewrite_fn(part) + eols[idx + 1])
        return "".join(out_pl)
    has_nl_redact_label = bool(
        span_veiler is not None
        and getattr(span_veiler, "_redact_label", None)
        and "\n" in str(span_veiler._redact_label)
    )
    uniform_cont = (
        all(cp == default_bp for cp in cont_prefixes)
        and not any(e not in ("", "\n") for e in eols)
        and not has_nl_redact_label
    )
    if not restore_tokens and not uniform_cont and (span_veiler is not None or edit is not None):
        rendered = _rewrite_multiline_per_line(
            stripped_parts,
            [""] + cont_prefixes,
            eols,
            span_veiler=span_veiler,
            edit=edit,
            token_mode=token_mode,
        )
        return text if rendered is None else rendered
    joined = "\n".join(stripped_parts)
    rewritten = rewrite_fn(joined)
    if rewritten == joined:
        return text
    new_lines = rewritten.split("\n")
    eff_bp = cont_prefixes[0] if cont_prefixes else default_bp
    default_eol = next((e for e in eols if e), "\n")
    if len(new_lines) == len(lines):
        out = [new_lines[0] + eols[0]]
        for idx, nb in enumerate(new_lines[1:]):
            out.append(cont_prefixes[idx] + nb + eols[idx + 1])
        return "".join(out)
    out = [new_lines[0] + (eols[-1] if len(new_lines) == 1 else default_eol)]
    for idx, nb in enumerate(new_lines[1:], start=1):
        eol = eols[-1] if idx == len(new_lines) - 1 else default_eol
        out.append(eff_bp + nb + eol)
    return "".join(out)


def _parse_ref_def_at(
    text: str,
    pos: int,
    *,
    bq_path: _ContainerPath = (),
    bq_depth: int = 0,
    max_leading_spaces: int = 3,
    allow_list_prefix: bool = True,
    in_para: bool = False,
    prefix_info: tuple[int, int, int] | None = None,
) -> _ParsedRefDef | None:
    """Parse a full CommonMark §4.7 link reference definition starting at line-start `pos`."""
    if not bq_path and bq_depth > 0:
        bq_path = ((0, bq_depth),)
    n = len(text)
    eol0, _ = _line_eol_end(text, pos)
    if prefix_info is not None:
        pref_len0, extra_ind0, col_after0 = prefix_info
    else:
        line0 = text[pos:eol0]
        bq_pref0, _, _, extra_ind0, col_after0, ok0 = _strip_path_cols(line0, bq_path)
        if not ok0:
            return None
        pref_len0 = len(bq_pref0)
    i = pos + pref_len0
    # Optional leading spaces/tabs (visual indent <= max_leading_spaces) and optional nested list markers
    col = col_after0
    ws = extra_ind0
    j = i
    while j < eol0 and text[j] in (" ", "\t"):
        step = 1 if text[j] == " " else (4 - (col % 4))
        if ws + step > max_leading_spaces:
            break
        ws += step
        col += step
        j += 1
    if ws > max_leading_spaces:
        return None
    if in_para:
        # In an open paragraph, only a paragraph-interrupting list marker (`- [r1]: ...`) can open a ref def!
        if not allow_list_prefix or j >= eol0 or text[j] == "[":
            return None
    if allow_list_prefix and j < eol0 and text[j] != "[":
        rest_for_lm = text[i:eol0]
        l_markers = _strip_nested_list_markers(
            rest_for_lm,
            max_leading_spaces,
            start_col=col_after0,
            extra_indent=extra_ind0,
            in_para=in_para,
        )
        if l_markers:
            _, last_end, _, _, last_ws, last_ci, is_emp = l_markers[-1]
            # CommonMark §5.2 Example 255: >=5 spaces after list marker starts an indented code block, not a ref def!
            if is_emp or last_ws >= 5:
                return None
            j = i + last_end
            col = col_after0 + last_ci - extra_ind0
            ws2 = 0
            while j < eol0 and text[j] in (" ", "\t"):
                step = 1 if text[j] == " " else (4 - (col % 4))
                if ws2 + step > 3:
                    break
                ws2 += step
                col += step
                j += 1
        elif in_para:
            return None
    if j >= eol0 or text[j] != "[":
        return None

    # 1. Parse [label] (may span multiple lines with no blank line, <= 999 chars)
    label_start = j + 1
    k = label_start
    label_end = -1
    while k < n and k - label_start <= 999:
        ch = text[k]
        if ch == "\\" and k + 1 < n and text[k + 1] in _ASCII_PUNCT:
            k += 2
            continue
        if ch == "[":
            return None
        if ch == "]":
            label_end = k
            break
        if ch in ("\r", "\n"):
            nxt = k + 2 if (ch == "\r" and k + 1 < n and text[k + 1] == "\n") else k + 1
            after_bq = _match_path_at_cont(text, nxt, bq_path)
            if after_bq == -1:
                return None
            # Reject blank line inside label
            eol_s, _ = _line_eol_end(text, after_bq)
            if not text[after_bq:eol_s].strip(" \t"):
                return None
            k = after_bq
            continue
        k += 1
    if label_end == -1:
        return None
    raw_label = text[label_start:label_end]
    clean_label = _strip_path_continuation_lines(raw_label, bq_path)
    if not _is_valid_ref_label(clean_label):
        return None
    norm_label = _normalize_ref_label(clean_label)
    if label_end + 1 >= n or text[label_end + 1] != ":":
        return None

    # 2. Optional spaces/tabs + at most 1 newline before destination
    p = label_end + 2
    while p < n and text[p] in (" ", "\t"):
        p += 1
    if p < n and text[p] in ("\r", "\n"):
        p += 2 if (text[p] == "\r" and p + 1 < n and text[p + 1] == "\n") else 1
        p = _match_path_at_cont(text, p, bq_path)
        if p == -1:
            return None
        while p < n and text[p] in (" ", "\t"):
            p += 1
    if p >= n or text[p] in ("\r", "\n"):
        return None

    # 3. Parse destination (<...> or unquoted balanced parens)
    if text[p] == "<":
        dest_start = p + 1
        q = dest_start
        while q < n and text[q] not in (">", "<", "\r", "\n"):
            if text[q] == "\\" and q + 1 < n and text[q + 1] in _ASCII_PUNCT:
                q += 2
                continue
            q += 1
        if q >= n or text[q] != ">":
            return None
        dest_end = q
        p = q + 1
    else:
        dest_start = p
        q = p
        depth = 0
        while q < n and text[q] not in (" ", "\t", "\r", "\n"):
            ch = text[q]
            if ord(ch) < 0x20 or ord(ch) == 0x7F:
                return None
            if ch == "\\" and q + 1 < n and text[q + 1] in _ASCII_PUNCT:
                q += 2
                continue
            if ch == "(":
                depth += 1
                if depth > 32:
                    return None
            elif ch == ")":
                if depth == 0:
                    return None
                depth -= 1
            q += 1
        if q == dest_start or depth != 0:
            return None
        dest_end = q
        p = q

    ws_after_dest_start = p
    while p < n and text[p] in (" ", "\t"):
        p += 1
    dest_at_eol = p >= n or text[p] in ("\r", "\n")
    dest_line_end = _line_eol_end(text, p)[1] if dest_at_eol else -1

    # 4. Try optional title
    title_pos = p
    has_sep = title_pos > ws_after_dest_start
    crossed_nl = False
    if title_pos < n and text[title_pos] in ("\r", "\n"):
        nxt = (
            title_pos + 2
            if (text[title_pos] == "\r" and title_pos + 1 < n and text[title_pos + 1] == "\n")
            else title_pos + 1
        )
        after_bq = _match_path_at_cont(text, nxt, bq_path)
        if after_bq != -1:
            title_pos = after_bq
            while title_pos < n and text[title_pos] in (" ", "\t"):
                title_pos += 1
            has_sep = True
            crossed_nl = True

    if has_sep and title_pos < n and text[title_pos] in ('"', "'", "("):
        oq = text[title_pos]
        cq = ")" if oq == "(" else oq
        ts = title_pos + 1
        q = ts
        t_close = -1
        while q < n:
            ch = text[q]
            if ch == "\\" and q + 1 < n and text[q + 1] in _ASCII_PUNCT:
                q += 2
                continue
            if oq == "(" and ch == "(":
                break
            if ch == cq:
                t_close = q
                break
            if ch in ("\r", "\n"):
                nxt = q + 2 if (ch == "\r" and q + 1 < n and text[q + 1] == "\n") else q + 1
                after_bq = _match_path_at_cont(text, nxt, bq_path)
                if after_bq == -1:
                    break
                eol_s, _ = _line_eol_end(text, after_bq)
                if not text[after_bq:eol_s].strip(" \t"):
                    break
                q = after_bq
                continue
            q += 1
        if t_close != -1:
            after_t = t_close + 1
            while after_t < n and text[after_t] in (" ", "\t"):
                after_t += 1
            if after_t >= n or text[after_t] in ("\r", "\n"):
                end_pos = _line_eol_end(text, after_t)[1] if after_t < n else n
                return _ParsedRefDef(
                    end_pos=end_pos,
                    label_start=label_start,
                    label_end=label_end,
                    dest_start=dest_start,
                    dest_end=dest_end,
                    title_start=ts,
                    title_end=t_close,
                    raw_label=clean_label,
                    norm_label=norm_label,
                )
        if crossed_nl and dest_at_eol:
            return _ParsedRefDef(
                end_pos=dest_line_end,
                label_start=label_start,
                label_end=label_end,
                dest_start=dest_start,
                dest_end=dest_end,
                title_start=None,
                title_end=None,
                raw_label=clean_label,
                norm_label=norm_label,
            )
        return None

    if dest_at_eol:
        return _ParsedRefDef(
            end_pos=dest_line_end,
            label_start=label_start,
            label_end=label_end,
            dest_start=dest_start,
            dest_end=dest_end,
            title_start=None,
            title_end=None,
            raw_label=clean_label,
            norm_label=norm_label,
        )
    return None


def _match_fence_opener_from_rest(
    rest: str,
    eff_list_ind: int,
    *,
    col_after: int = 0,
    extra_ind: int = 0,
    in_para: bool = False,
) -> tuple[str, int, int] | None:
    """Match a fenced code block opener on already-peeled `rest`.

    Returns `(fence_char, fence_len, container_indent)` or None.
    """
    ind = extra_ind + _visual_indent(rest, start_col=col_after)
    max_indent = eff_list_ind + 3
    if ind > max_indent:
        return None
    # 1. List-first-line fence (`- ```py`, `- - ```py`)
    f_markers = _strip_nested_list_markers(
        rest, max_indent, start_col=col_after, extra_indent=extra_ind, in_para=in_para
    )
    if f_markers:
        _, last_end, _, _, ws_after, marker_col, is_emp = f_markers[-1]
        if not is_emp and ws_after < 5:
            after_ind = _visual_indent(
                rest, start_col=col_after + marker_col - extra_ind, pos=last_end
            )
            if after_ind <= 3:
                s = rest[last_end:].lstrip(" \t")
                f = _check_fence_chars(s)
                if f is not None:
                    return f[0], f[1], marker_col
    # 2. Direct or list-indented fence
    s = rest.lstrip(" \t")
    f = _check_fence_chars(s)
    if f is not None:
        container_ind = eff_list_ind if (eff_list_ind > 0 and ind >= eff_list_ind) else 0
        return f[0], f[1], container_ind
    return None


def _check_fence_chars(s: str) -> tuple[str, int] | None:
    if not s or s[0] not in ("`", "~"):
        return None
    fchar = s[0]
    flen = 0
    while flen < len(s) and s[flen] == fchar:
        flen += 1
    if flen < 3:
        return None
    info = s[flen:]
    if fchar == "`" and "`" in info:
        return None
    return fchar, flen


def _is_fence_closer(
    line_body: str,
    bq_path: _ContainerPath,
    fence_char: str,
    fence_len: int,
    container_indent: int,
) -> bool:
    _, rest, _, extra_ind, col_after, ok = _strip_path_cols(line_body, bq_path)
    if not ok:
        return False
    ind = extra_ind + _visual_indent(rest, start_col=col_after)
    if ind > container_indent + 3:
        return False
    s = rest.lstrip(" \t")
    if not s or s[0] != fence_char:
        return False
    k = 0
    while k < len(s) and s[k] == fence_char:
        k += 1
    return k >= fence_len and not s[k:].strip(" \t")


def _match_html_block_start(rest: str, *, max_indent: int = 3, start_col: int = 0, extra_indent: int = 0) -> int:
    """Return CommonMark §4.6 HTML block type (1..7) if `rest` opens an HTML block, else 0."""
    ind = extra_indent + _visual_indent(rest, start_col=start_col)
    if ind > max_indent:
        return 0
    s = rest.lstrip(" \t")
    if not s.startswith("<"):
        return 0
    if _HTML_TYPE1_START_RE.match(s):
        return 1
    if s.startswith("<!--"):
        return 2
    if s.startswith("<?"):
        return 3
    if len(s) >= 3 and s[1] == "!" and s[2].isascii() and s[2].isalpha():
        return 4
    if s.startswith("<![CDATA["):
        return 5
    m6 = _HTML_TYPE6_RE.match(s)
    if m6 and m6.group(1).lower() in _HTML_TYPE6_TAGS:
        return 6
    if _HTML_TYPE7_OPEN_RE.match(s) or _HTML_TYPE7_CLOSE_RE.match(s):
        return 7
    return 0


def _html_block_ends_on_line(html_type: int, rest: str) -> bool:
    if html_type == 1:
        return bool(_HTML_TYPE1_END_RE.search(rest))
    if html_type == 2:
        return "-->" in rest
    if html_type == 3:
        return "?>" in rest
    if html_type == 4:
        return ">" in rest
    if html_type == 5:
        return "]]>" in rest
    return False


def _is_shadowable_unveil_autolink(
    rest: str, rewrite_raw, *, token_mode: TokenMode = "key"
) -> bool:
    """Return True if `rest` is a standalone `<token>` whose restored text is a CommonMark URI/email autolink."""
    s = rest.strip(" \t")
    if not (s.startswith("<") and s.endswith(">") and len(s) >= 5):
        return False
    inner = s[1:-1]
    if any(c in inner for c in " \t\r\n<>"):
        return False
    if token_mode == "key" and "veilkit-" not in inner:
        return False
    if _URI_AUTOLINK_RE.match(inner) or _EMAIL_AUTOLINK_RE.match(inner):
        return False
    restored = rewrite_raw(inner)
    return restored != inner and bool(
        _URI_AUTOLINK_RE.match(restored) or _EMAIL_AUTOLINK_RE.match(restored)
    )


def _line_is_atx_or_thematic(
    rest: str,
    ind: int,
    max_indent: int,
    *,
    col_after: int = 0,
    extra_ind: int = 0,
    allow_list: bool = True,
) -> tuple[str | None, int]:
    """Match ATX heading or thematic break directly or after nested list marker(s) (`- # H`, `- - ---`)."""
    if ind > max_indent:
        return None, 0
    rest_s = rest.lstrip(" \t")
    hm = _ATX_HEADING_BODY_RE.match(rest_s)
    if hm is not None:
        return "atx", (len(rest) - len(rest_s)) + hm.end()
    if _THEMATIC_BREAK_BODY_RE.match(rest_s) is not None:
        return "thematic", len(rest)
    if allow_list:
        hd_markers = _strip_nested_list_markers(
            rest, max_indent, start_col=col_after, extra_indent=extra_ind
        )
        if hd_markers:
            _, last_end, _, _, ws_after, content_ind, is_emp = hd_markers[-1]
            if not is_emp and ws_after < 5:
                after_col = col_after + content_ind - extra_ind
                if _visual_indent(rest, start_col=after_col, pos=last_end) <= 3:
                    after_m = rest[last_end:]
                    after_s = after_m.lstrip(" \t")
                    hm2 = _ATX_HEADING_BODY_RE.match(after_s)
                    if hm2 is not None:
                        return "atx", last_end + (len(after_m) - len(after_s)) + hm2.end()
                    if _THEMATIC_BREAK_BODY_RE.match(after_s) is not None:
                        return "thematic", len(rest)
    return None, 0


def _cont_bq_prefix(bp: str, path: _ContainerPath) -> str:
    if not path:
        return ""
    if bp and ">" in bp and all(ch in " \t>" for ch in bp):
        return bp
    return _path_default_prefix(path)


def _scan_or_rewrite_gap(
    gap: str,
    *,
    gap_start: int,
    at_line_start: bool,
    line_starts: list[int],
    full_lines: list[tuple[str, str]],
    line_ctx: _DocLineContext,
    code_blocks: bool,
    inline_code: bool,
    links: bool,
    rewrite_raw,
    rewrite_label,
    restore_tokens: bool,
    defined_refs: dict[str, str],
    collect_only: bool = False,
    block_ranges_out: list[tuple[int, int]] | None = None,
    whole: bool = False,
    edit: EditText | None = None,
    span_veiler: _Pseudonymizer | None = None,
    token_mode: TokenMode = "key",
    defined_refs_restored: dict[str, str] | None = None,
    shadow_tag_prefix: str = "vkr",
) -> str:
    """Scan or rewrite one pulldown-cmark gap (strictly disjoint from prose_spans)."""
    n = len(gap)
    out: list[str] = []
    pos = 0
    n_ctx = len(line_ctx.paths)

    def line_idx_at(local_pos: int) -> int:
        doc_pos = gap_start + local_pos
        return bisect_right(line_starts, doc_pos) - 1

    def line_info_at(local_pos: int, body: str) -> tuple[_ContainerPath, int, int, int, int]:
        idx = line_idx_at(local_pos)
        if (
            0 <= idx < n_ctx
            and line_starts[idx] == gap_start + local_pos
            and line_ctx.prefix_lens[idx] <= len(body)
        ):
            return (
                line_ctx.paths[idx],
                line_ctx.prefix_lens[idx],
                line_ctx.extra_indents[idx],
                line_ctx.cols_after[idx],
                line_ctx.list_indents[idx],
            )
        return (), 0, 0, 0, 0

    def full_line_at(local_pos: int, fallback: str) -> str:
        idx = line_idx_at(local_pos)
        if 0 <= idx < len(full_lines) and line_starts[idx] == gap_start + local_pos:
            return full_lines[idx][0]
        return fallback

    def record_block(start_local: int, end_local: int) -> None:
        if block_ranges_out is not None and end_local > start_local:
            block_ranges_out.append((gap_start + start_local, gap_start + end_local))

    # Track active paragraph container path so non-interrupting constructs (indented code, Type 7 HTML,
    # direct ref defs, non-1 ordered lists) respect BOTH same-path and lazy blockquote continuations.
    para_path: _ContainerPath | None
    active_path: _ContainerPath
    active_bq_prefix: str
    if at_line_start:
        prev_li = bisect_right(line_starts, gap_start - 1) - 1 if gap_start > 0 else -1
        para_path = line_ctx.open_para_paths[prev_li] if 0 <= prev_li < n_ctx else None
        active_path = para_path if para_path is not None else ()
        active_bq_prefix = _path_default_prefix(active_path) if active_path else ""
    else:
        li0 = line_idx_at(0)
        if 0 <= li0 < n_ctx:
            para_path = line_ctx.open_para_paths[li0]
            active_path = para_path if para_path is not None else ()
            bp0 = (
                full_lines[li0][0][: line_ctx.prefix_lens[li0]]
                if li0 < len(full_lines) and line_ctx.paths[li0] == active_path
                else ""
            )
            active_bq_prefix = _cont_bq_prefix(bp0, active_path)
        else:
            para_path = ()
            active_path = ()
            active_bq_prefix = ""

    while pos < n:
        if at_line_start:
            eol_s, next_pos = _line_eol_end(gap, pos)
            line_body = gap[pos:eol_s]
            line_eol = gap[eol_s:next_pos]

            # 1. Blank line terminates any open paragraph
            if not line_body.strip(" \t"):
                if not collect_only:
                    out.append(line_body + line_eol)
                pos = next_pos
                para_path = None
                active_path = ()
                active_bq_prefix = ""
                continue

            cur_path, plen, extra_ind, col_after, eff_list_ind = line_info_at(pos, line_body)
            bq_prefix = line_body[:plen]
            rest = line_body[plen:]
            # Inside a blockquote container, a blank line (`>`, `>   >`) terminates any open paragraph
            # (Note: if `gap` ended mid-line before a prose span, `line_eol` is empty and loop terminates cleanly.)
            if cur_path and not rest.strip(" \t"):
                if not collect_only:
                    out.append(line_body + line_eol)
                pos = next_pos
                para_path = None
                active_path = cur_path
                active_bq_prefix = _cont_bq_prefix(bq_prefix, cur_path)
                continue

            in_same_para = para_path is not None and cur_path == para_path
            in_open_para = para_path is not None and _is_path_prefix(cur_path, para_path)

            # 2. Fenced code block (can interrupt a paragraph; check full document line!)
            full_line_here = full_line_at(pos, line_body)
            full_rest = full_line_here[plen:] if plen <= len(full_line_here) else rest
            fence = _match_fence_opener_from_rest(
                full_rest, eff_list_ind, col_after=col_after, extra_ind=extra_ind, in_para=in_open_para
            )
            if fence is not None:
                f_char, f_len, f_container_ind = fence
                blk_start = pos
                inner_lines: list[tuple[str, str]] = []
                close_line = ""
                cur = next_pos
                while cur < n:
                    e2, nxt2 = _line_eol_end(gap, cur)
                    b2 = gap[cur:e2]
                    eol2 = gap[e2:nxt2]
                    _, r2, _, e_ind2, col2, path_ok = _strip_path_cols(b2, cur_path)
                    if not path_ok:
                        break
                    # CommonMark §5.2: fenced code blocks inside lists cannot lazily continue
                    if (
                        f_container_ind > 0
                        and r2.strip(" \t")
                        and (e_ind2 + _visual_indent(r2, start_col=col2)) < f_container_ind
                    ):
                        break
                    if _is_fence_closer(b2, cur_path, f_char, f_len, f_container_ind):
                        close_line = b2 + eol2
                        cur = nxt2
                        break
                    inner_lines.append((b2, eol2))
                    cur = nxt2
                record_block(blk_start, cur)
                if not collect_only:
                    out.append(line_body + line_eol)
                    if code_blocks and inner_lines:
                        if cur_path:
                            exp_fprefs: list[str] = []
                            for b2, _ in inner_lines:
                                fp2, r2, _, ei2, c2, _ = _strip_path_cols(b2, cur_path)
                                if f_container_ind > 0 and r2.strip(" \t"):
                                    sp2, _ = _strip_visual_cols(
                                        r2, f_container_ind, start_col=c2, extra_indent=ei2
                                    )
                                    exp_fprefs.append(fp2 + sp2)
                                else:
                                    exp_fprefs.append(fp2)
                            out.append(
                                _rewrite_indented_block_joined(
                                    inner_lines,
                                    rewrite_raw,
                                    explicit_prefixes=exp_fprefs,
                                    whole=whole,
                                    edit=edit,
                                    span_veiler=span_veiler,
                                    restore_tokens=restore_tokens,
                                    token_mode=token_mode,
                                )
                            )
                        elif f_container_ind == 0:
                            out.append(
                                _rewrite_indented_block_joined(
                                    inner_lines,
                                    rewrite_raw,
                                    fixed_prefix="",
                                    whole=whole,
                                    edit=edit,
                                    span_veiler=span_veiler,
                                    restore_tokens=restore_tokens,
                                    token_mode=token_mode,
                                )
                            )
                        else:
                            out.append(
                                _rewrite_indented_block_joined(
                                    inner_lines,
                                    rewrite_raw,
                                    strip_code_indent=f_container_ind,
                                    whole=whole,
                                    edit=edit,
                                    span_veiler=span_veiler,
                                    restore_tokens=restore_tokens,
                                    token_mode=token_mode,
                                )
                            )
                    else:
                        out.extend(b + e for b, e in inner_lines)
                    if close_line:
                        out.append(close_line)
                pos = cur
                at_line_start = True
                para_path = None
                continue

            # 3. HTML block (CommonMark §4.6 Types 1-7; direct Type 7 cannot interrupt an open paragraph,
            #    while list-first-line `- <span>` opens a new list item with NO open paragraph!)
            ind = extra_ind + _visual_indent(rest, start_col=col_after)
            html_max_ind = eff_list_ind + 3
            html_type = _match_html_block_start(
                rest, max_indent=html_max_ind, start_col=col_after, extra_indent=extra_ind
            )
            if html_type == 7 and in_open_para:
                html_type = 0
            html_first_line = rest
            html_container_ind = eff_list_ind if (eff_list_ind > 0 and ind >= eff_list_ind) else 0
            if html_type == 0 and ind <= html_max_ind:
                h_markers = _strip_nested_list_markers(
                    rest, html_max_ind, start_col=col_after, extra_indent=extra_ind, in_para=in_open_para
                )
                if h_markers:
                    _, last_h_end, _, _, ws_after_h, ci_h, is_emp_h = h_markers[-1]
                    if not is_emp_h and ws_after_h < 5:
                        after_h = rest[last_h_end:]
                        ht_l = _match_html_block_start(
                            after_h,
                            max_indent=3,
                            start_col=col_after + ci_h - extra_ind,
                        )
                        if ht_l:
                            html_type = ht_l
                            html_first_line = after_h
                            html_container_ind = ci_h
            # On unveil with links=True, a veiled autolink `<token>` (already shadowed for pulldown-cmark)
            # is an inline autolink, NOT a Type 7 HTML block!
            if (
                html_type == 7
                and restore_tokens
                and links
                and _is_shadowable_unveil_autolink(html_first_line, rewrite_raw, token_mode=token_mode)
            ):
                html_type = 0
            if html_type:
                blk_start = pos
                cur = next_pos
                if not _html_block_ends_on_line(html_type, html_first_line):
                    while cur < n:
                        e2, nxt2 = _line_eol_end(gap, cur)
                        b2 = gap[cur:e2]
                        _, r2, _, ei2, c2, path_ok_h = _strip_path_cols(b2, cur_path)
                        if not path_ok_h:
                            break
                        if (
                            html_container_ind > 0
                            and r2.strip(" \t")
                            and (ei2 + _visual_indent(r2, start_col=c2)) < html_container_ind
                        ):
                            break
                        if html_type in (6, 7):
                            if not r2.strip(" \t"):
                                break
                            cur = nxt2
                        else:
                            cur = nxt2
                            if _html_block_ends_on_line(html_type, r2):
                                break
                record_block(blk_start, cur)
                if not collect_only:
                    out.append(gap[blk_start:cur])
                pos = cur
                at_line_start = True
                para_path = None
                continue

            # 4. Link reference definition (CommonMark §4.7: direct cannot interrupt an open paragraph,
            #    while list-first-line `- [r1]: url` starts a new list item!)
            ref_max_ws = eff_list_ind + 3
            ref_def = _parse_ref_def_at(
                gap,
                pos,
                bq_path=cur_path,
                max_leading_spaces=ref_max_ws,
                allow_list_prefix=True,
                in_para=in_open_para,
                prefix_info=(plen, extra_ind, col_after),
            )
            if ref_def is not None:
                record_block(pos, ref_def.end_pos)
                if collect_only:
                    if ref_def.norm_label not in defined_refs:
                        defined_refs[ref_def.norm_label] = f"[{ref_def.raw_label}]: x"
                    if restore_tokens and links and defined_refs_restored is not None:
                        restored_lbl = _normalize_ref_label(rewrite_raw(ref_def.raw_label))
                        if (
                            restored_lbl
                            and restored_lbl != ref_def.norm_label
                            and restored_lbl not in defined_refs_restored
                        ):
                            defined_refs_restored[restored_lbl] = (
                                f"{shadow_tag_prefix}{len(defined_refs_restored)}"
                            )
                else:
                    if links:
                        ref_cont_bp = _cont_bq_prefix(bq_prefix, cur_path)
                        pieces: list[str] = [
                            gap[pos : ref_def.label_start],
                            _rewrite_bq_continuation_span(
                                gap[ref_def.label_start : ref_def.label_end],
                                rewrite_raw,
                                cur_path,
                                bq_prefix=ref_cont_bp,
                                per_line=whole,
                                span_veiler=span_veiler,
                                edit=edit,
                                restore_tokens=restore_tokens,
                                token_mode=token_mode,
                            ),
                            gap[ref_def.label_end : ref_def.dest_start],
                            rewrite_raw(gap[ref_def.dest_start : ref_def.dest_end]),
                        ]
                        if ref_def.title_start is not None and ref_def.title_end is not None:
                            pieces.append(gap[ref_def.dest_end : ref_def.title_start])
                            pieces.append(
                                _rewrite_bq_continuation_span(
                                    gap[ref_def.title_start : ref_def.title_end],
                                    rewrite_raw,
                                    cur_path,
                                    bq_prefix=ref_cont_bp,
                                    per_line=whole,
                                    span_veiler=span_veiler,
                                    edit=edit,
                                    restore_tokens=restore_tokens,
                                    token_mode=token_mode,
                                )
                            )
                            pieces.append(gap[ref_def.title_end : ref_def.end_pos])
                        else:
                            pieces.append(gap[ref_def.dest_end : ref_def.end_pos])
                        out.append("".join(pieces))
                    else:
                        out.append(gap[pos : ref_def.end_pos])
                pos = ref_def.end_pos
                at_line_start = True
                para_path = None
                continue

            # 5. Indented code block (CommonMark §4.4: direct cannot interrupt an open paragraph;
            #    list-first-line `-     code` interrupts via paragraph-interrupting list marker!)
            min_code_indent = eff_list_ind + 4
            list_indented_code_prefix = ""
            list_indented_cont_min = min_code_indent
            if ind <= eff_list_ind + 3:
                ic_markers = _strip_nested_list_markers(
                    rest,
                    eff_list_ind + 3,
                    start_col=col_after,
                    extra_indent=extra_ind,
                    in_para=in_open_para,
                )
                if ic_markers:
                    _, last_ic_end, _, last_ic_mcol, ws_after_m, _, is_emp_ic = ic_markers[-1]
                    if not is_emp_ic and ws_after_m >= 5:
                        list_indented_code_prefix = bq_prefix + rest[:last_ic_end]
                        list_indented_cont_min = last_ic_mcol + 5
            if list_indented_code_prefix or (
                not in_open_para and ind >= min_code_indent and rest.strip(" \t")
            ):
                blk_start = pos
                if list_indented_code_prefix:
                    cont_min = list_indented_cont_min
                    cont_lines: list[tuple[str, str]] = []
                    cur = next_pos
                    while cur < n:
                        e2, nxt2 = _line_eol_end(gap, cur)
                        b2 = gap[cur:e2]
                        eol2 = gap[e2:nxt2]
                        _, r2, _, ei2, c2, path_ok_c = _strip_path_cols(b2, cur_path)
                        if not path_ok_c:
                            break
                        if not r2.strip(" \t"):
                            cont_lines.append((b2, eol2))
                            cur = nxt2
                            continue
                        if (ei2 + _visual_indent(r2, start_col=c2)) >= cont_min:
                            cont_lines.append((b2, eol2))
                            cur = nxt2
                            continue
                        break
                    while (
                        cont_lines
                        and not _strip_path_cols(cont_lines[-1][0], cur_path)[1].strip(" \t")
                    ):
                        db, de = cont_lines.pop()
                        cur -= len(db) + len(de)
                    record_block(blk_start, cur)
                    if not collect_only:
                        if code_blocks:
                            all_list_code = [(line_body, line_eol), *cont_lines]
                            exp_prefs = [list_indented_code_prefix]
                            for b2, _ in cont_lines:
                                if cur_path:
                                    bp2, r2, _, ei2, c2, _ = _strip_path_cols(b2, cur_path)
                                    if not r2.strip(" \t"):
                                        exp_prefs.append(bp2)
                                    else:
                                        sp2, _ = _strip_visual_cols(
                                            r2, cont_min, start_col=c2, extra_indent=ei2
                                        )
                                        exp_prefs.append(bp2 + sp2)
                                else:
                                    exp_prefs.append(
                                        "" if not b2.strip(" \t") else _strip_visual_cols(b2, cont_min)[0]
                                    )
                            out.append(
                                _rewrite_indented_block_joined(
                                    all_list_code,
                                    rewrite_raw,
                                    explicit_prefixes=exp_prefs,
                                    whole=whole,
                                    edit=edit,
                                    span_veiler=span_veiler,
                                    restore_tokens=restore_tokens,
                                    token_mode=token_mode,
                                )
                            )
                        else:
                            out.append(line_body + line_eol)
                            out.extend(b + e for b, e in cont_lines)
                    pos = cur
                    at_line_start = True
                    para_path = None
                    continue

                code_lines: list[tuple[str, str]] = [(line_body, line_eol)]
                cur = next_pos
                while cur < n:
                    e2, nxt2 = _line_eol_end(gap, cur)
                    b2 = gap[cur:e2]
                    eol2 = gap[e2:nxt2]
                    _, r2, _, ei2, c2, path_ok_i = _strip_path_cols(b2, cur_path)
                    if not path_ok_i:
                        break
                    if not r2.strip(" \t"):
                        code_lines.append((b2, eol2))
                        cur = nxt2
                        continue
                    if (ei2 + _visual_indent(r2, start_col=c2)) >= min_code_indent:
                        code_lines.append((b2, eol2))
                        cur = nxt2
                        continue
                    break
                while (
                    len(code_lines) > 1
                    and not _strip_path_cols(code_lines[-1][0], cur_path)[1].strip(" \t")
                ):
                    dropped_b, dropped_e = code_lines.pop()
                    cur -= len(dropped_b) + len(dropped_e)
                record_block(blk_start, cur)
                if not collect_only:
                    if code_blocks:
                        if cur_path:
                            exp_c_prefs: list[str] = []
                            for idx_c, (b2, _) in enumerate(code_lines):
                                if idx_c == 0:
                                    sp0, _ = _strip_visual_cols(
                                        rest, min_code_indent, start_col=col_after, extra_indent=extra_ind
                                    )
                                    exp_c_prefs.append(bq_prefix + sp0)
                                else:
                                    bp2, r2, _, ei2, c2, _ = _strip_path_cols(b2, cur_path)
                                    if not r2.strip(" \t"):
                                        exp_c_prefs.append(bp2)
                                    else:
                                        sp2, _ = _strip_visual_cols(
                                            r2, min_code_indent, start_col=c2, extra_indent=ei2
                                        )
                                        exp_c_prefs.append(bp2 + sp2)
                            out.append(
                                _rewrite_indented_block_joined(
                                    code_lines,
                                    rewrite_raw,
                                    explicit_prefixes=exp_c_prefs,
                                    whole=whole,
                                    edit=edit,
                                    span_veiler=span_veiler,
                                    restore_tokens=restore_tokens,
                                    token_mode=token_mode,
                                )
                            )
                        else:
                            out.append(
                                _rewrite_indented_block_joined(
                                    code_lines,
                                    rewrite_raw,
                                    strip_code_indent=min_code_indent,
                                    whole=whole,
                                    edit=edit,
                                    span_veiler=span_veiler,
                                    restore_tokens=restore_tokens,
                                    token_mode=token_mode,
                                )
                            )
                    else:
                        out.extend(b + e for b, e in code_lines)
                pos = cur
                at_line_start = True
                para_path = None
                continue

            # 6. ATX heading & 7. Thematic break / Setext underline (including `- # Heading` and `- ---`!)
            allow_list_hd = not in_open_para or _is_para_interrupting_list(rest, ind, eff_list_ind + 3)
            hd_kind, hd_pref_len = _line_is_atx_or_thematic(
                rest,
                ind,
                eff_list_ind + 3,
                col_after=col_after,
                extra_ind=extra_ind,
                allow_list=allow_list_hd,
            )
            if hd_kind == "atx":
                prefix_end = pos + len(bq_prefix) + hd_pref_len
                if not collect_only:
                    out.append(gap[pos:prefix_end])
                    line_rest = gap[prefix_end:eol_s]
                    if line_rest:
                        out.append(
                            _rewrite_inline_extensions(
                                line_rest,
                                inline_code=inline_code,
                                links=links,
                                rewrite_raw=rewrite_raw,
                                rewrite_label=rewrite_label,
                                restore_tokens=restore_tokens,
                                defined_refs=defined_refs,
                                defined_refs_restored=defined_refs_restored,
                            )
                        )
                    out.append(line_eol)
                pos = next_pos
                at_line_start = True
                para_path = None
                continue

            rest_s = rest.lstrip(" \t")
            if hd_kind == "thematic" or (
                in_same_para
                and eff_list_ind <= ind <= eff_list_ind + 3
                and _SETEXT_UNDERLINE_BODY_RE.match(rest_s) is not None
            ):
                if not collect_only:
                    out.append(line_body + line_eol)
                pos = next_pos
                at_line_start = True
                para_path = None
                continue

            # 8. Blockquote / list marker prefix before inline content on this line
            # CommonMark §5.2: bare list marker (`+`, `*`, `-`, `1.`) CANNOT interrupt an open paragraph!
            bm_line = (
                _strip_nested_list_markers(
                    rest,
                    eff_list_ind + 3,
                    start_col=col_after,
                    extra_indent=extra_ind,
                    in_para=in_open_para,
                )
                if ind <= eff_list_ind + 3
                else []
            )
            if bm_line and bm_line[-1][6]:
                if not collect_only:
                    out.append(line_body + line_eol)
                pos = next_pos
                at_line_start = True
                para_path = None
                active_path = cur_path
                active_bq_prefix = _cont_bq_prefix(bq_prefix, cur_path)
                continue

            adv = len(bq_prefix) + (bm_line[-1][1] if bm_line else 0)
            if adv > 0:
                if not collect_only:
                    out.append(line_body[:adv])
                pos += adv
            at_line_start = False
            if bm_line or not in_open_para or cur_path == para_path:
                para_path = cur_path
                active_path = cur_path
                active_bq_prefix = _cont_bq_prefix(bq_prefix, cur_path)
            else:
                # Lazy blockquote continuation (`cur_path` strictly shallower than `para_path`):
                # preserve `para_path` so subsequent lines still recognize the open blockquote paragraph!
                active_path = para_path
                active_bq_prefix = _path_default_prefix(para_path)
            if adv > 0:
                continue

        if not at_line_start and gap[pos] in ("\r", "\n"):
            _, nxt_nl = _line_eol_end(gap, pos)
            if not collect_only:
                out.append(gap[pos:nxt_nl])
            pos = nxt_nl
            at_line_start = True
            continue

        # Inline segment inside a gap: consume until blank line or paragraph-interrupting block!
        # If `para_path is None` (e.g. inline code/link/HTML at end of an ATX heading), stop at THIS line's EOL!
        seg_start = pos
        seg_end = pos
        while seg_end < n:
            _, nxt = _line_eol_end(gap, seg_end)
            seg_end = nxt
            if para_path is None or seg_end >= n:
                break
            neol, _ = _line_eol_end(gap, seg_end)
            nline = gap[seg_end:neol]
            if not nline.strip(" \t"):
                break
            npath, nplen, nei, ncol, neff_li = line_info_at(seg_end, nline)
            if not _is_path_prefix(npath, active_path):
                break
            nrest = nline[nplen:]
            if npath and not nrest.strip(" \t"):
                break
            n_max_ind = neff_li + 3
            nind = nei + _visual_indent(nrest, start_col=ncol)
            nrest_s = nrest.lstrip(" \t")
            nhtml = _match_html_block_start(
                nrest,
                max_indent=n_max_ind,
                start_col=ncol,
                extra_indent=nei,
            )
            nfull_line = full_line_at(seg_end, nline)
            nfull_rest = nfull_line[nplen:] if nplen <= len(nfull_line) else nrest
            if (
                _match_fence_opener_from_rest(
                    nfull_rest, neff_li, col_after=ncol, extra_ind=nei, in_para=True
                )
                is not None
                or (1 <= nhtml <= 6)
                or (nind <= n_max_ind and _ATX_HEADING_BODY_RE.match(nrest_s) is not None)
                or (nind <= n_max_ind and _THEMATIC_BREAK_BODY_RE.match(nrest_s) is not None)
                or (
                    npath == active_path
                    and neff_li <= nind <= n_max_ind
                    and _SETEXT_UNDERLINE_BODY_RE.match(nrest_s) is not None
                )
                or _is_para_interrupting_list(nrest, nind, n_max_ind)
            ):
                break
        if not collect_only:
            chunk = gap[seg_start:seg_end]
            if active_path:
                rw_for_inline = (
                    lambda s, _path=active_path, _p=active_bq_prefix: _rewrite_bq_continuation_span(
                        s,
                        rewrite_raw,
                        _path,
                        bq_prefix=_p,
                        per_line=whole,
                        span_veiler=span_veiler,
                        edit=edit,
                        restore_tokens=restore_tokens,
                        token_mode=token_mode,
                    )
                )
                if rewrite_label is not None:
                    def _rl_bq(
                        lbl: str,
                        depth: int,
                        *,
                        is_image: bool = False,
                        _path: _ContainerPath = active_path,
                        _p: str = active_bq_prefix,
                    ) -> str:
                        if "\n" not in lbl and "\r" not in lbl:
                            return _rewrite_bq_continuation_span(
                                lbl,
                                lambda clean: rewrite_label(clean, depth, is_image=is_image),
                                _path,
                                bq_prefix=_p,
                                per_line=False,
                            )
                        lines_l = _split_lines(lbl)
                        if len(lines_l) <= 1:
                            return rewrite_label(lbl, depth, is_image=is_image)
                        default_bp_l = _p if _p else _path_default_prefix(_path)
                        cont_prefs_l: list[str] = []
                        stripped_l: list[str] = [lines_l[0][0]]
                        eols_l: list[str] = [lines_l[0][1]]
                        for lb_l, le_l in lines_l[1:]:
                            bp_l, rest_l, matched_l, _, _, _ = _strip_path_cols(lb_l, _path)
                            if not matched_l:
                                bp_l, rest_l = "", lb_l
                            cont_prefs_l.append(bp_l)
                            stripped_l.append(rest_l)
                            eols_l.append(le_l)
                        uniform_l = all(cp == default_bp_l for cp in cont_prefs_l) and not any(
                            e not in ("", "\n") for e in eols_l
                        )
                        joined_l = "\n".join(stripped_l)
                        rewritten_l = rewrite_label(
                            joined_l, depth, is_image=is_image, no_collapse=(not uniform_l)
                        )
                        if rewritten_l == joined_l:
                            return lbl
                        new_l = rewritten_l.split("\n")
                        if len(new_l) == len(lines_l):
                            out_l = [new_l[0] + eols_l[0]]
                            for idx_l, nb_l in enumerate(new_l[1:]):
                                out_l.append(cont_prefs_l[idx_l] + nb_l + eols_l[idx_l + 1])
                            return "".join(out_l)
                        eff_bp_l = cont_prefs_l[0] if cont_prefs_l else default_bp_l
                        def_eol_l = next((e for e in eols_l if e), "\n")
                        out_l = [new_l[0] + (eols_l[-1] if len(new_l) == 1 else def_eol_l)]
                        for idx_l, nb_l in enumerate(new_l[1:], start=1):
                            eol_l = eols_l[-1] if idx_l == len(new_l) - 1 else def_eol_l
                            out_l.append(eff_bp_l + nb_l + eol_l)
                        return "".join(out_l)

                    rl_for_inline = _rl_bq
                else:
                    rl_for_inline = None
            else:
                rw_for_inline = rewrite_raw
                rl_for_inline = rewrite_label
            out.append(
                _rewrite_inline_extensions(
                    chunk,
                    inline_code=inline_code,
                    links=links,
                    rewrite_raw=rw_for_inline,
                    rewrite_label=rl_for_inline,
                    restore_tokens=restore_tokens,
                    defined_refs=defined_refs,
                    bq_path=active_path,
                    defined_refs_restored=defined_refs_restored,
                )
            )
        pos = seg_end
        at_line_start = pos > 0 and gap[pos - 1] in ("\n", "\r")
        if para_path is not None:
            para_path = active_path

    return "" if collect_only else "".join(out)


def _split_gfm_cells(line: str) -> list[tuple[str, bool]]:
    """Split a GFM table row into (segment, is_pipe) preserving escaped `\\|` and inline code."""
    bt_index = _index_backtick_runs(line) if "`" in line else {}
    parts: list[tuple[str, bool]] = []
    n = len(line)
    start = 0
    i = 0
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n and line[i + 1] in _ASCII_PUNCT:
            i += 2
            continue
        if ch == "`":
            j = i + 1
            while j < n and line[j] == "`":
                j += 1
            close = _find_closing_backticks_indexed(bt_index, j, j - i)
            i = close + (j - i) if close != -1 else j
            continue
        if ch == "|":
            if i > start:
                parts.append((line[start:i], False))
            parts.append(("|", True))
            start = i + 1
        i += 1
    if start < n:
        parts.append((line[start:], False))
    return parts


def _line_overlaps_ranges(
    line_start: int, line_end: int, ranges: list[tuple[int, int]]
) -> bool:
    if not ranges:
        return False
    idx = bisect_right(ranges, (line_start, 10**18)) - 1
    if idx >= 0 and ranges[idx][1] > line_start:
        return True
    if idx + 1 < len(ranges) and ranges[idx + 1][0] < line_end:
        return True
    return False


def _is_gfm_block_interrupter(
    line_body: str, active_list_indent: int, *, full_body: str = "", line_start: int = 0
) -> bool:
    """Return True if `line_body` starts a non-table CommonMark block (heading, bq, list, fence, ref def)."""
    _, rest, bq_d, ei, col, _ = _strip_container_bq_cols(line_body, active_list_indent)
    if bq_d > 0:
        return True
    if _match_fence_opener_from_rest(rest, active_list_indent, col_after=col, extra_ind=ei) is not None:
        return True
    ind = ei + _visual_indent(rest, start_col=col)
    max_ind = active_list_indent + 3
    rest_s = rest.lstrip(" \t")
    if ind <= max_ind and _ATX_HEADING_BODY_RE.match(rest_s) is not None:
        return True
    if ind <= max_ind and _THEMATIC_BREAK_BODY_RE.match(rest_s) is not None:
        return True
    if ind <= max_ind and _LIST_MARKER_RE.match(rest) is not None:
        return True
    if _match_html_block_start(rest, max_indent=max_ind, start_col=col, extra_indent=ei) != 0:
        return True
    if full_body and _parse_ref_def_at(
        full_body, line_start, bq_path=(), max_leading_spaces=max_ind, allow_list_prefix=False
    ) is not None:
        return True
    return False


# ---------------------------------------------------------------------------
# Native & Extended Markdown Rewriting
# ---------------------------------------------------------------------------


def _rewrite_native(
    source: str,
    edit: EditText,
    *,
    whole: bool = False,
    grouped_veiler: _Pseudonymizer | None = None,
    restore_tokens: bool = False,
    polisher: ProsePolisher | None = None,
    token_mode: TokenMode = "key",
    strip_guard: str = "",
    strip_guard_every: bool = False,
) -> str:
    if not source or not source.strip():
        return source

    guard_pending = bool(strip_guard)

    def prose(text: str, line_alone: bool = False) -> str | None:
        nonlocal guard_pending
        guard_len = 0
        if strip_guard and (strip_guard_every or guard_pending):
            if not strip_guard_every:
                guard_pending = False
            if text.startswith(strip_guard):
                guard_len = len(strip_guard)
            elif strip_guard.endswith(" ") and text == strip_guard[:-1]:
                return None
        body = text[guard_len:] if guard_len else text
        if not body:
            return None
        if restore_tokens:
            edits = _merge_restore_edits(body, edit, offset=guard_len)
        else:
            left, right = _prose_bounds(body) if whole else (0, len(body))
            edits = [
                (
                    guard_len + left + start,
                    guard_len + left + stop,
                    _markdown_token(token, token_mode),
                )
                for start, stop, token in edit(body[left:right], whole)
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
                "Markdown detection needs the veilkit-native-formats wheel released with this Veilkit version: "
                + _native_formats.install_hint("veilkit-native-formats")
            ) from None
        group_guard_pending = [bool(strip_guard)]
        return rewrite_groups(
            source,
            partial(
                _veil_group,
                grouped_veiler,
                strip_guard=strip_guard,
                strip_guard_every=strip_guard_every,
                guard_pending=group_guard_pending,
            ),
        )
    if (
        polisher is None
        or _AMBIGUOUS_PROSE.search(source)
        or _has_ambiguous_quotes(source)
    ):
        return native.rewrite_markdown(source, prose)
    return native.rewrite_markdown(source, prose, classify_prose=True)


def _apply_line0_guard(text: str) -> tuple[str, str, list[tuple[int, int]]]:
    """Prepend a unique invisible guard on line 0 ONLY so inline labels never form blocks.

    By CommonMark §3.1, only line 0 lost its preceding `[` delimiter; continuation lines `1..k`
    already sat at column 0 in the original document and cannot interrupt an open paragraph.
    Using a line-0-only guard keeps continuation lines clean for multi-line inline HTML,
    ref keys, and image dests/titles, and adds only O(1) bytes (avoiding 16 MiB blowup).
    """
    core = "\u2060"
    while core in text:
        core += "\u2060"
    guard = core + " "
    return guard + text, guard, [(0, len(guard))]


def _strip_guard_range(
    text: str, s: int, e: int, guard_spans: list[tuple[int, int]]
) -> str:
    """Return `text[s:e]` with all exact inserted guard intervals removed."""
    if s >= e or not guard_spans:
        return text[s:e]
    # Find first guard span whose end > s via binary search on start (spans are disjoint & sorted).
    lo, hi = 0, len(guard_spans)
    while lo < hi:
        mid = (lo + hi) // 2
        if guard_spans[mid][1] <= s:
            lo = mid + 1
        else:
            hi = mid
    if lo >= len(guard_spans) or guard_spans[lo][0] >= e:
        return text[s:e]
    parts: list[str] = []
    cur = s
    idx = lo
    while idx < len(guard_spans):
        gs, ge = guard_spans[idx]
        if gs >= e:
            break
        if gs > cur:
            parts.append(text[cur:gs])
        cur = max(cur, min(ge, e))
        idx += 1
    if cur < e:
        parts.append(text[cur:e])
    return "".join(parts)


def _strip_line0_guard(text: str, guard: str) -> str:
    if text.startswith(guard):
        return text[len(guard) :]
    core = guard[:-1]
    if text.startswith(core):
        return text[len(core) :]
    return text


def _referenced_def_suffix(
    text: str, defined_refs: dict[str, str], *, include_links: bool = False
) -> str:
    """Build an O(|text|) verbatim ref-def suffix ONLY for ref constructs actually in `text`.

    Skips backtick code spans, inline HTML tags (`<span title="`">`), and inline link
    destinations/titles (`[link](url "a ` b")`) so embedded backticks never swallow `[ref]`.
    """
    if not defined_refs or (not include_links and "![" not in text) or "[" not in text:
        return ""
    use_full_index = "`" in text and ("<" in text or "(" in text)
    index = _build_inline_index(text, need_links=True) if use_full_index else None
    bt_index = index.bt_index if index is not None else (_index_backtick_runs(text) if "`" in text else {})
    html_dq = [p for p, c in enumerate(text) if c == '"'] if (use_full_index and "<" in text and '"' in text) else []
    html_sq = [p for p, c in enumerate(text) if c == "'"] if (use_full_index and "<" in text and "'" in text) else []
    skip_dest_at: dict[int, int] = {}
    snippets: list[str] = []
    seen: set[str] = set()
    n = len(text)
    i = 0
    while i < n:
        skip_to = skip_dest_at.get(i)
        if skip_to is not None:
            i = skip_to
            continue
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in _ASCII_PUNCT:
            i += 2
            continue
        if ch == "`":
            j = i + 1
            while j < n and text[j] == "`":
                j += 1
            cnt = j - i
            close = _find_closing_backticks_indexed(bt_index, j, cnt)
            if close != -1 and (
                index is None or not _has_blank_line_in(index.blank_p1, index.blank_p2, j, close)
            ):
                i = close + cnt
            else:
                i = j
            continue
        if ch == "<" and index is not None:
            j = i + 1
            while j < n and text[j] not in " \t\r\n<>":
                j += 1
            if j < n and text[j] == ">" and j > i + 1:
                inner_a = text[i + 1 : j]
                if _URI_AUTOLINK_RE.match(inner_a) or _EMAIL_AUTOLINK_RE.match(inner_a):
                    i = j + 1
                    continue
            html_end = _skip_inline_html(
                text,
                i,
                html_dq,
                html_sq,
                index.blank_p1,
                index.blank_p2,
                index.html_cache,
            )
            if html_end != -1:
                i = html_end
                continue
        if ch == "[":
            if index is not None:
                br_end = index.bracket_map.get(i, -1)
                if (
                    br_end != -1
                    and br_end + 1 < n
                    and text[br_end + 1] == "("
                    and not _has_blank_line_in(index.blank_p1, index.blank_p2, i, br_end)
                ):
                    parsed = _parse_inline_dest_raw(
                        text,
                        br_end + 1,
                        index.unquoted_dest,
                        index.paren_title_close,
                        index.dq_positions,
                        index.sq_positions,
                        index.blank_p1,
                        index.blank_p2,
                    )
                    if parsed is not None:
                        skip_dest_at[br_end + 1] = parsed[4] + 1
            lim = min(n, i + 1001)
            j = i + 1
            close_br = -1
            while j < lim:
                cj = text[j]
                if cj == "\\" and j + 1 < lim and text[j + 1] in _ASCII_PUNCT:
                    j += 2
                    continue
                if cj == "[":
                    break
                if cj == "]":
                    close_br = j
                    break
                j += 1
            if close_br != -1:
                cand = text[i + 1 : close_br]
                if _is_valid_ref_label(cand):
                    norm = _normalize_ref_label(cand)
                    if norm in defined_refs and norm not in seen:
                        seen.add(norm)
                        snippets.append(defined_refs[norm].rstrip("\r\n"))
            i += 1
            continue
        i += 1
    if not snippets:
        return ""
    return "\n\n" + "\n".join(snippets) + "\n"


def _shadow_unveil_autolinks(
    text: str, rewrite_raw, *, token_mode: TokenMode = "key"
) -> str:
    """Replace veiled `<token>` autolinks with exact same-length synthetic URI autolinks for probing.

    Prevents `pulldown-cmark` from parsing `<veilkit-...-token>` (or hyphenated semantic tokens)
    as CommonMark Type 7 HTML blocks or inline HTML during `unveil` prose/gap partitioning.
    """
    if "<" not in text or ">" not in text:
        return text
    if token_mode == "key" and "veilkit-" not in text:
        return text
    n = len(text)
    out: list[str] | None = None
    last = 0
    i = 0
    while i < n:
        lt = text.find("<", i)
        if lt == -1:
            break
        # Skip backslash-escaped `\<`
        bs = 0
        p = lt - 1
        while p >= 0 and text[p] == "\\":
            bs += 1
            p -= 1
        if bs % 2 == 1:
            i = lt + 1
            continue
        j = lt + 1
        while j < n and text[j] not in " \t\r\n<>":
            j += 1
        if j < n and text[j] == ">" and j - (lt + 1) >= 3:
            inner = text[lt + 1 : j]
            if (
                (token_mode != "key" or "veilkit-" in inner)
                and not _URI_AUTOLINK_RE.match(inner)
                and not _EMAIL_AUTOLINK_RE.match(inner)
            ):
                restored = rewrite_raw(inner)
                if restored != inner and (
                    _URI_AUTOLINK_RE.match(restored) or _EMAIL_AUTOLINK_RE.match(restored)
                ):
                    if out is None:
                        out = []
                    out.append(text[last : lt + 1])
                    out.append("ab:" + "a" * (len(inner) - 3))
                    last = j
                    i = j + 1
                    continue
        i = lt + 1
    if out is None:
        return text
    out.append(text[last:])
    return "".join(out)


def _make_same_len_ref_shadow(
    inner: str, tag: str, *, bq_path: _ContainerPath = ()
) -> tuple[str, str]:
    """Return (same_len_shadow, normalized_shadow_label) preserving newlines and container prefixes."""
    if "\n" not in inner and "\r" not in inner:
        if len(inner) < len(tag):
            return inner, ""
        return tag + " " * (len(inner) - len(tag)), tag
    lines = _split_lines(inner)
    prefixes: list[str] = []
    bodies: list[str] = []
    eols: list[str] = []
    for idx, (lb, le) in enumerate(lines):
        if idx == 0 or not bq_path:
            prefixes.append("")
            bodies.append(lb)
        else:
            bp, rest, matched, _, _, _ = _strip_path_cols(lb, bq_path)
            if matched:
                prefixes.append(bp)
                bodies.append(rest)
            else:
                prefixes.append("")
                bodies.append(lb)
        eols.append(le)
    tag_line = -1
    for idx, b in enumerate(bodies):
        if len(b) >= len(tag):
            tag_line = idx
            break
    if tag_line == -1:
        return inner, ""
    out_parts: list[str] = []
    norm_tokens: list[str] = []
    last_idx = len(bodies) - 1
    for idx, (p, b, e) in enumerate(zip(prefixes, bodies, eols)):
        if idx == tag_line:
            sb = tag + " " * (len(b) - len(tag))
            norm_tokens.append(tag)
        elif idx == 0 or idx == last_idx:
            sb = " " * len(b)
        elif b:
            sb = "x" + " " * (len(b) - 1)
            norm_tokens.append("x")
        else:
            sb = ""
        out_parts.append(p + sb + e)
    shadow = "".join(out_parts)
    if len(shadow) != len(inner):
        return inner, ""
    return shadow, _normalize_ref_label(" ".join(norm_tokens))


def _shadow_unveil_ref_keys_inline(
    text: str,
    defined_refs_restored: dict[str, str],
    rewrite_raw,
    *,
    token_mode: TokenMode = "key",
    bq_path: _ContainerPath = (),
    defined_refs: dict[str, str] | frozenset[str] = (),
    extra_norms_out: list[str],
    seen_norms: set[str],
) -> str:
    """Shadow `[token-ref]` keys inside ONE single inline segment (block-disjoint, O(|text|)).

    Respects inline code spans, autolinks, inline HTML tags (`<span title="`">`), and inline link
    destinations/titles (`[link](url "a ` b")`) without recursion via `skip_dest_at`.
    """
    if not text or "[" not in text or "]" not in text:
        return text
    if token_mode == "key" and "veilkit-" not in text:
        return text
    index = _build_inline_index(
        text,
        need_links=True,
        defined_refs=defined_refs,
        bq_path=bq_path,
        defined_refs_restored=defined_refs_restored,
        rewrite_raw=rewrite_raw,
    )
    valid_label_closes = {
        end_p
        for start_p, end_p in index.bracket_map.items()
        if (
            start_p not in index.forbidden_link_opens
            or _is_unescaped_bang(text, start_p)
        )
        and not _has_blank_line_in(index.blank_p1, index.blank_p2, start_p, end_p)
    }
    html_dq = [p for p, c in enumerate(text) if c == '"'] if "<" in text and '"' in text else []
    html_sq = [p for p, c in enumerate(text) if c == "'"] if "<" in text and "'" in text else []
    n = len(text)
    out: list[str] | None = None
    last = 0
    skip_dest_at: dict[int, int] = {}
    i = 0
    while i < n:
        skip_to = skip_dest_at.get(i)
        if skip_to is not None:
            i = skip_to
            continue
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in _ASCII_PUNCT:
            i += 2
            continue
        if ch == "`":
            j = i + 1
            while j < n and text[j] == "`":
                j += 1
            cnt = j - i
            close_bt = _find_closing_backticks_indexed(index.bt_index, j, cnt)
            if close_bt != -1 and not _has_blank_line_in(index.blank_p1, index.blank_p2, j, close_bt):
                i = close_bt + cnt
            else:
                i = j
            continue
        if ch == "<":
            j = i + 1
            while j < n and text[j] not in " \t\r\n<>":
                j += 1
            if j < n and text[j] == ">" and j > i + 1:
                inner_a = text[i + 1 : j]
                if _URI_AUTOLINK_RE.match(inner_a) or _EMAIL_AUTOLINK_RE.match(inner_a):
                    i = j + 1
                    continue
            html_end = _skip_inline_html(
                text,
                i,
                html_dq,
                html_sq,
                index.blank_p1,
                index.blank_p2,
                index.html_cache,
                bq_path=bq_path,
            )
            if html_end != -1:
                i = html_end
                continue
        if ch == "[":
            # CommonMark §6.5: if `[ref]` immediately follows a valid `[label]`, full reference link
            # `[label][ref]` takes precedence over `[ref](dest)`! Check shadowing FIRST in that case.
            follows_label = (i - 1) in valid_label_closes
            if not follows_label:
                # If `[label](dest [title])` is a valid inline link, skip its `(dest [title])` when reached
                # while still scanning inside `label` for nested ref images/links!
                br_end = index.bracket_map.get(i, -1)
                if (
                    br_end != -1
                    and br_end + 1 < n
                    and text[br_end + 1] == "("
                    and not _has_blank_line_in(index.blank_p1, index.blank_p2, i, br_end)
                ):
                    parsed = _parse_inline_dest_raw(
                        text,
                        br_end + 1,
                        index.unquoted_dest,
                        index.paren_title_close,
                        index.dq_positions,
                        index.sq_positions,
                        index.blank_p1,
                        index.blank_p2,
                        bq_path=bq_path,
                    )
                    if parsed is not None:
                        skip_dest_at[br_end + 1] = parsed[4] + 1
                        i += 1
                        continue
            # CommonMark §4.7 ref label scan (<= 999 chars, stops on unescaped `[` or blank line -> O(n) total)
            lim = min(n, i + 1001)
            j = i + 1
            close_br = -1
            while j < lim:
                cj = text[j]
                if cj == "\\" and j + 1 < lim and text[j + 1] in _ASCII_PUNCT:
                    j += 2
                    continue
                if cj == "[":
                    break
                if cj == "]":
                    close_br = j
                    break
                if cj in ("\r", "\n"):
                    nxt = j + 2 if (cj == "\r" and j + 1 < n and text[j + 1] == "\n") else j + 1
                    eol_s, _ = _line_eol_end(text, nxt)
                    nline_r = text[nxt:eol_s]
                    if bq_path:
                        _, r_l, matched_l, _, _, _ = _strip_path_cols(nline_r, bq_path)
                        rem_r = r_l if matched_l else nline_r
                    else:
                        rem_r = nline_r
                    if not rem_r.strip(" \t"):
                        break
                j += 1
            if close_br != -1:
                inner = text[i + 1 : close_br]
                if token_mode != "key" or "veilkit-" in inner:
                    clean_inner = _strip_path_continuation_lines(inner, bq_path)
                    restored = rewrite_raw(clean_inner)
                    if restored != clean_inner:
                        rnorm = _normalize_ref_label(restored)
                        tag = defined_refs_restored.get(rnorm)
                        if tag is not None:
                            shadow_inner, shadow_norm = _make_same_len_ref_shadow(
                                inner, tag, bq_path=bq_path
                            )
                            if shadow_norm:
                                if out is None:
                                    out = []
                                out.append(text[last : i + 1])
                                out.append(shadow_inner)
                                last = close_br
                                if shadow_norm not in seen_norms:
                                    seen_norms.add(shadow_norm)
                                    extra_norms_out.append(shadow_norm)
                                i = close_br + 1
                                continue
            if follows_label:
                br_end = index.bracket_map.get(i, -1)
                if (
                    br_end != -1
                    and br_end + 1 < n
                    and text[br_end + 1] == "("
                    and not _has_blank_line_in(index.blank_p1, index.blank_p2, i, br_end)
                ):
                    parsed = _parse_inline_dest_raw(
                        text,
                        br_end + 1,
                        index.unquoted_dest,
                        index.paren_title_close,
                        index.dq_positions,
                        index.sq_positions,
                        index.blank_p1,
                        index.blank_p2,
                        bq_path=bq_path,
                    )
                    if parsed is not None:
                        skip_dest_at[br_end + 1] = parsed[4] + 1
                        i += 1
                        continue
        i += 1
    if out is None:
        return text
    out.append(text[last:])
    return "".join(out)


def _shadow_unveil_ref_keys(
    text: str,
    defined_refs_restored: dict[str, str],
    rewrite_raw,
    *,
    token_mode: TokenMode = "key",
    inline_only: bool = False,
    defined_refs: dict[str, str] | frozenset[str] = (),
    line_ctx: _DocLineContext | None = None,
) -> tuple[str, list[str]]:
    """Replace `[token-ref]` brackets with exact same-length canonical keys for probing (block-aware, O(n))."""
    if not defined_refs_restored or "[" not in text or "]" not in text:
        return text, []
    if token_mode == "key" and "veilkit-" not in text:
        return text, []
    extra_norms: list[str] = []
    seen_norms: set[str] = set()
    if inline_only:
        shadowed = _shadow_unveil_ref_keys_inline(
            text,
            defined_refs_restored,
            rewrite_raw,
            token_mode=token_mode,
            defined_refs=defined_refs,
            extra_norms_out=extra_norms,
            seen_norms=seen_norms,
        )
        return shadowed, extra_norms

    # Block-aware document scan: never let literal backticks in ATX headings, fences, HTML blocks,
    # or indented code blocks pair across block boundaries with ref keys in subsequent paragraphs!
    lines = _split_lines(text)
    line_starts: list[int] = []
    acc = 0
    for lb, le in lines:
        line_starts.append(acc)
        acc += len(lb) + len(le)
    if line_ctx is None:
        line_ctx = _compute_line_context(lines, full_text=text, line_starts=line_starts)
    n_ctx = len(line_ctx.paths)

    def line_info_at(p: int, body: str) -> tuple[_ContainerPath, int, int, int, int]:
        idx = bisect_right(line_starts, p) - 1
        if 0 <= idx < n_ctx and line_starts[idx] == p and line_ctx.prefix_lens[idx] <= len(body):
            return (
                line_ctx.paths[idx],
                line_ctx.prefix_lens[idx],
                line_ctx.extra_indents[idx],
                line_ctx.cols_after[idx],
                line_ctx.list_indents[idx],
            )
        return (), 0, 0, 0, 0

    n = len(text)
    out: list[str] = []
    pos = 0
    para_path: _ContainerPath | None = None

    while pos < n:
        eol_s, next_pos = _line_eol_end(text, pos)
        line_body = text[pos:eol_s]
        line_eol = text[eol_s:next_pos]
        if not line_body.strip(" \t"):
            out.append(line_body + line_eol)
            pos = next_pos
            para_path = None
            continue

        cur_path, plen, extra_ind, col_after, eff_li = line_info_at(pos, line_body)
        bq_prefix = line_body[:plen]
        rest = line_body[plen:]
        if cur_path and not rest.strip(" \t"):
            out.append(line_body + line_eol)
            pos = next_pos
            para_path = None
            continue
        in_same_para = para_path is not None and cur_path == para_path
        in_open_para = para_path is not None and _is_path_prefix(cur_path, para_path)
        ind = extra_ind + _visual_indent(rest, start_col=col_after)

        # 1. Fenced code block -> copy verbatim (never let fence backticks interfere!)
        fence = _match_fence_opener_from_rest(
            rest, eff_li, col_after=col_after, extra_ind=extra_ind, in_para=in_open_para
        )
        if fence is not None:
            f_char, f_len, f_ci = fence
            cur = next_pos
            while cur < n:
                e2, nxt2 = _line_eol_end(text, cur)
                b2 = text[cur:e2]
                _, r2, _, ei2, c2, lok = _strip_path_cols(b2, cur_path)
                if not lok:
                    break
                if f_ci > 0 and r2.strip(" \t") and (ei2 + _visual_indent(r2, start_col=c2)) < f_ci:
                    break
                cur = nxt2
                if _is_fence_closer(b2, cur_path, f_char, f_len, f_ci):
                    break
            out.append(text[pos:cur])
            pos = cur
            para_path = None
            continue

        # 2. HTML block -> copy verbatim
        html_type = _match_html_block_start(
            rest, max_indent=eff_li + 3, start_col=col_after, extra_indent=extra_ind
        )
        if html_type == 7 and in_open_para:
            html_type = 0
        html_first = rest
        html_ci = eff_li if (eff_li > 0 and ind >= eff_li) else 0
        if html_type == 0 and ind <= eff_li + 3:
            h_markers = _strip_nested_list_markers(
                rest, eff_li + 3, start_col=col_after, extra_indent=extra_ind, in_para=in_open_para
            )
            if h_markers:
                _, last_h_end, _, _, ws_after_h, ci_h, is_emp_h = h_markers[-1]
                if not is_emp_h and ws_after_h < 5:
                    after_h = rest[last_h_end:]
                    ht_l = _match_html_block_start(
                        after_h, max_indent=3, start_col=col_after + ci_h - extra_ind
                    )
                    if ht_l:
                        html_type = ht_l
                        html_first = after_h
                        html_ci = ci_h
        if html_type:
            cur = next_pos
            if not _html_block_ends_on_line(html_type, html_first):
                while cur < n:
                    e2, nxt2 = _line_eol_end(text, cur)
                    b2 = text[cur:e2]
                    _, r2, _, ei2, c2, lok = _strip_path_cols(b2, cur_path)
                    if not lok:
                        break
                    if html_ci > 0 and r2.strip(" \t") and (ei2 + _visual_indent(r2, start_col=c2)) < html_ci:
                        break
                    if html_type in (6, 7):
                        if not r2.strip(" \t"):
                            break
                        cur = nxt2
                    else:
                        cur = nxt2
                        if _html_block_ends_on_line(html_type, r2):
                            break
            out.append(text[pos:cur])
            pos = cur
            para_path = None
            continue

        # 3. Reference definition -> shadow `[label]` directly (no backtick-skipping needed!)
        ref_def = _parse_ref_def_at(
            text,
            pos,
            bq_path=cur_path,
            max_leading_spaces=eff_li + 3,
            allow_list_prefix=True,
            in_para=in_open_para,
            prefix_info=(plen, extra_ind, col_after),
        )
        if ref_def is not None:
            raw_lbl_slice = text[ref_def.label_start : ref_def.label_end]
            restored_lbl = rewrite_raw(ref_def.raw_label)
            tag = (
                defined_refs_restored.get(_normalize_ref_label(restored_lbl))
                if restored_lbl != ref_def.raw_label
                else None
            )
            if tag is not None:
                sh_lbl, sh_norm = _make_same_len_ref_shadow(
                    raw_lbl_slice, tag, bq_path=cur_path
                )
                if sh_norm:
                    if sh_norm not in seen_norms:
                        seen_norms.add(sh_norm)
                        extra_norms.append(sh_norm)
                    out.append(
                        text[pos : ref_def.label_start]
                        + sh_lbl
                        + text[ref_def.label_end : ref_def.end_pos]
                    )
                    pos = ref_def.end_pos
                    para_path = None
                    continue
            out.append(text[pos : ref_def.end_pos])
            pos = ref_def.end_pos
            para_path = None
            continue

        # 4. Indented code block (including list-first-line `-     code` / `- -     code` >=5 spaces) -> copy verbatim
        is_list_ind_code = False
        ic_cont_min = eff_li + 4
        if ind <= eff_li + 3:
            ic_markers = _strip_nested_list_markers(
                rest, eff_li + 3, start_col=col_after, extra_indent=extra_ind, in_para=in_open_para
            )
            if ic_markers:
                _, _, _, last_ic_mcol, ws_after_ic, _, is_emp_ic = ic_markers[-1]
                if not is_emp_ic and ws_after_ic >= 5:
                    is_list_ind_code = True
                    ic_cont_min = last_ic_mcol + 5
        if is_list_ind_code or (not in_open_para and ind >= eff_li + 4 and rest.strip(" \t")):
            cur = next_pos
            while cur < n:
                e2, nxt2 = _line_eol_end(text, cur)
                b2 = text[cur:e2]
                _, r2, _, ei2, c2, lok = _strip_path_cols(b2, cur_path)
                if not lok:
                    break
                if not r2.strip(" \t") or (ei2 + _visual_indent(r2, start_col=c2)) >= ic_cont_min:
                    cur = nxt2
                    continue
                break
            out.append(text[pos:cur])
            pos = cur
            para_path = None
            continue

        # 5. ATX heading -> shadow THIS SINGLE LINE ONLY!
        allow_list_hd = not in_open_para or _is_para_interrupting_list(rest, ind, eff_li + 3)
        hd_kind, hd_pref_len = _line_is_atx_or_thematic(
            rest, ind, eff_li + 3, col_after=col_after, extra_ind=extra_ind, allow_list=allow_list_hd
        )
        if hd_kind == "atx":
            pref_end = pos + len(bq_prefix) + hd_pref_len
            out.append(text[pos:pref_end])
            out.append(
                _shadow_unveil_ref_keys_inline(
                    text[pref_end:eol_s],
                    defined_refs_restored,
                    rewrite_raw,
                    token_mode=token_mode,
                    defined_refs=defined_refs,
                    extra_norms_out=extra_norms,
                    seen_norms=seen_norms,
                )
            )
            out.append(line_eol)
            pos = next_pos
            para_path = None
            continue

        if hd_kind == "thematic" or (
            in_same_para
            and eff_li <= ind <= eff_li + 3
            and _SETEXT_UNDERLINE_BODY_RE.match(rest.lstrip(" \t")) is not None
        ):
            out.append(line_body + line_eol)
            pos = next_pos
            para_path = None
            continue

        # 5b. Bare list marker (`-`, `> -`, `1.`) does NOT open a paragraph!
        bm_sh = (
            _strip_nested_list_markers(
                rest, eff_li + 3, start_col=col_after, extra_indent=extra_ind, in_para=in_open_para
            )
            if ind <= eff_li + 3
            else []
        )
        if bm_sh and bm_sh[-1][6]:
            out.append(line_body + line_eol)
            pos = next_pos
            para_path = None
            continue

        # 6. Paragraph chunk: collect lines up to blank line or paragraph-interrupting block,
        #    then shadow inline within THIS paragraph chunk ONLY!
        seg_start = pos
        seg_end = next_pos
        seg_path = para_path if (in_open_para and not bm_sh and para_path is not None) else cur_path
        while seg_end < n:
            neol, nnxt = _line_eol_end(text, seg_end)
            nline = text[seg_end:neol]
            if not nline.strip(" \t"):
                break
            npath, nplen, nei, ncol, neff_li = line_info_at(seg_end, nline)
            if not _is_path_prefix(npath, seg_path):
                break
            nrest = nline[nplen:]
            if npath and not nrest.strip(" \t"):
                break
            n_max_ind = neff_li + 3
            nind = nei + _visual_indent(nrest, start_col=ncol)
            nrest_s = nrest.lstrip(" \t")
            nhtml = _match_html_block_start(
                nrest, max_indent=n_max_ind, start_col=ncol, extra_indent=nei
            )
            if (
                _match_fence_opener_from_rest(
                    nrest, neff_li, col_after=ncol, extra_ind=nei, in_para=True
                )
                is not None
                or (1 <= nhtml <= 6)
                or (nind <= n_max_ind and _ATX_HEADING_BODY_RE.match(nrest_s) is not None)
                or (nind <= n_max_ind and _THEMATIC_BREAK_BODY_RE.match(nrest_s) is not None)
                or (
                    npath == seg_path
                    and neff_li <= nind <= n_max_ind
                    and _SETEXT_UNDERLINE_BODY_RE.match(nrest_s) is not None
                )
                or _is_para_interrupting_list(nrest, nind, n_max_ind)
            ):
                break
            seg_end = nnxt

        out.append(
            _shadow_unveil_ref_keys_inline(
                text[seg_start:seg_end],
                defined_refs_restored,
                rewrite_raw,
                token_mode=token_mode,
                bq_path=seg_path,
                defined_refs=defined_refs,
                extra_norms_out=extra_norms,
                seen_norms=seen_norms,
            )
        )
        pos = seg_end
        para_path = seg_path

    return "".join(out), extra_norms


def _probe_with_unveil_shadows(
    text: str,
    rewrite_raw,
    defined_refs_restored: dict[str, str],
    *,
    links: bool,
    classify_prose: bool = False,
    token_mode: TokenMode = "key",
    defined_refs: dict[str, str] | frozenset[str] = (),
    line_ctx: _DocLineContext | None = None,
) -> list[tuple[int, int, bool]]:
    """Run `_probe_native_prose_spans` with exact same-length autolink and tokenized ref-key shadows."""
    shadow = (
        _shadow_unveil_autolinks(text, rewrite_raw, token_mode=token_mode)
        if links
        else text
    )
    if links and defined_refs_restored:
        shadow, extra_norms = _shadow_unveil_ref_keys(
            shadow,
            defined_refs_restored,
            rewrite_raw,
            token_mode=token_mode,
            defined_refs=defined_refs,
            line_ctx=line_ctx,
        )
        if extra_norms:
            prefix = "".join(f"[{sn}]: x\n" for sn in extra_norms) + "\n"
            if _fits_native_limit(prefix + shadow):
                raw_spans = _probe_native_prose_spans(
                    prefix + shadow, classify_prose=classify_prose
                )
                off = len(prefix)
                return [(ps - off, pe - off, la) for ps, pe, la in raw_spans if ps >= off]
    return _probe_native_prose_spans(shadow, classify_prose=classify_prose)


def _fits_native_limit(text: str) -> bool:
    if len(text) * 4 <= _LIMIT:
        return True
    return len(text.encode("utf-8")) <= _LIMIT


def _join_within_limit(head: str, suffix: str = "", extra: str = "") -> str:
    if suffix or extra:
        cand = head + suffix + extra
        if _fits_native_limit(cand):
            return cand
        if extra and _fits_native_limit(head + extra):
            return head + extra
        if suffix and _fits_native_limit(head + suffix):
            return head + suffix
    return head


def _pick_unique_shadow_prefix(text: str) -> str:
    """Pick a short lowercase ASCII tag prefix absent from `text.lower()` in O(n) so shadow refs never collide."""
    lower = text.lower()
    for cand in ("qx", "zx", "vq", "vk", "vkr"):
        if cand not in lower:
            return cand
    prefix = "vkr"
    while prefix in lower:
        prefix += "x"
    return prefix


def _pick_unique_table_tag(
    body: str, span_veiler: _Pseudonymizer | None
) -> str:
    """Pick a random uppercase alphanumeric table placeholder tag absent from `body` and veil/redact outputs."""
    redact_lbl = (
        str(span_veiler._redact_label)
        if (span_veiler is not None and getattr(span_veiler, "_redact_label", None))
        else ""
    )
    sem_pref = (
        str(span_veiler.semantic_prefix)
        if (span_veiler is not None and getattr(span_veiler, "semantic_prefix", None))
        else ""
    )
    while True:
        tag = f"VKTBL{secrets.token_hex(8).upper()}"
        if (
            tag not in body
            and (not redact_lbl or tag not in redact_lbl)
            and (not sem_pref or tag not in sem_pref)
        ):
            return tag


def _rewrite_extended(
    source: str,
    edit: EditText,
    *,
    whole: bool = False,
    grouped_veiler: _Pseudonymizer | None = None,
    span_veiler: _Pseudonymizer | None = None,
    restore_tokens: bool = False,
    polisher: ProsePolisher | None = None,
    token_mode: TokenMode = "key",
    code_blocks: bool = False,
    inline_code: bool = False,
    links: bool = False,
    tables: bool = False,
    frontmatter: bool = False,
) -> str:
    """Rewrite Markdown using pulldown-cmark's exact prose/gap partition plus opt-in surfaces."""
    def rewrite_raw(text: str) -> str:
        return _apply_raw_text(
            text,
            edit,
            whole=whole,
            restore_tokens=restore_tokens,
            token_mode=token_mode,
        )

    if frontmatter:
        fm_text, body = _split_frontmatter(source)
        fm_out = (
            _rewrite_frontmatter(
                fm_text,
                rewrite_raw,
                whole=whole,
                edit=edit,
                span_veiler=span_veiler,
                restore_tokens=restore_tokens,
                token_mode=token_mode,
            )
            if fm_text
            else ""
        )
    else:
        fm_out, body = "", source
    if not body:
        return fm_out

    # 1. Obtain exact pulldown-cmark prose intervals and complement gaps ONCE on `body`.
    # On `unveil` with `links=True`, shadow veiled `<token>` autolinks before probing so they never
    # trigger Type 7 HTML block parsing in pulldown-cmark.
    use_polisher = (
        restore_tokens
        and polisher is not None
        and not _AMBIGUOUS_PROSE.search(body)
        and not _has_ambiguous_quotes(body)
    )
    initial_probe_in = (
        _shadow_unveil_autolinks(body, rewrite_raw, token_mode=token_mode)
        if (restore_tokens and links)
        else body
    )
    prose_spans = _probe_native_prose_spans(initial_probe_in, classify_prose=use_polisher)
    gaps = _complement_spans(len(body), prose_spans)

    body_lines = _split_lines(body)
    line_starts: list[int] = []
    pos_acc = 0
    for b, e in body_lines:
        line_starts.append(pos_acc)
        pos_acc += len(b) + len(e)
    probe_lines = _split_lines(initial_probe_in) if initial_probe_in is not body else body_lines
    line_ctx = _compute_line_context(
        probe_lines, full_text=initial_probe_in, line_starts=line_starts
    )

    # 2. Pre-scan all gaps to collect exact CommonMark §4.7 defined ref labels and block-level ranges.
    defined_refs: dict[str, str] = {}
    defined_refs_restored: dict[str, str] = {}
    shadow_tag_prefix = _pick_unique_shadow_prefix(body) if (restore_tokens and links) else "vkr"
    block_ranges: list[tuple[int, int]] = []
    for g_start, g_end in gaps:
        _scan_or_rewrite_gap(
            body[g_start:g_end],
            gap_start=g_start,
            at_line_start=(g_start == 0 or body[g_start - 1] in ("\n", "\r")),
            line_starts=line_starts,
            full_lines=body_lines,
            line_ctx=line_ctx,
            code_blocks=code_blocks,
            inline_code=inline_code,
            links=links,
            rewrite_raw=rewrite_raw,
            rewrite_label=None,
            restore_tokens=restore_tokens,
            defined_refs=defined_refs,
            collect_only=True,
            block_ranges_out=block_ranges,
            whole=whole,
            edit=edit,
            span_veiler=span_veiler,
            token_mode=token_mode,
            defined_refs_restored=defined_refs_restored,
            shadow_tag_prefix=shadow_tag_prefix,
        )
    block_ranges.sort()

    def rewrite_raw_no_collapse(text: str) -> str:
        if restore_tokens or ("\n" not in text and "\r" not in text):
            return rewrite_raw(text)
        lines_nc = _split_lines(text)
        if len(lines_nc) <= 1 and (not lines_nc or not lines_nc[0][1]):
            return rewrite_raw(text)
        if whole:
            return "".join((rewrite_raw(lb) if lb else "") + le for lb, le in lines_nc)
        rendered_nc = _rewrite_multiline_per_line(
            [lb for lb, _ in lines_nc],
            [""] * len(lines_nc),
            [le for _, le in lines_nc],
            span_veiler=span_veiler,
            edit=edit,
            token_mode=token_mode,
        )
        return text if rendered_nc is None else rendered_nc

    def rewrite_label(
        label_raw: str, depth: int, *, is_image: bool = False, no_collapse: bool = False
    ) -> str:
        if not label_raw:
            return label_raw
        eff_raw = rewrite_raw_no_collapse if no_collapse else rewrite_raw
        eff_lbl = (
            (lambda lr, d, *, is_image=False: rewrite_label(lr, d, is_image=is_image, no_collapse=True))
            if no_collapse
            else rewrite_label
        )
        if depth >= _MAX_INLINE_DEPTH:
            return eff_raw(label_raw)
        if restore_tokens:
            guarded, _, gspans = _apply_line0_guard(label_raw)
            if not _fits_native_limit(guarded):
                if _fits_native_limit(label_raw):
                    guarded, gspans = label_raw, []
                else:
                    return eff_raw(label_raw)
            suffix = _referenced_def_suffix(label_raw, defined_refs, include_links=is_image)
            g_shadow = (
                _shadow_unveil_autolinks(guarded, rewrite_raw, token_mode=token_mode)
                if links
                else guarded
            )
            extra_norms: list[str] = []
            if links and defined_refs_restored:
                g_shadow, extra_norms = _shadow_unveil_ref_keys(
                    g_shadow,
                    defined_refs_restored,
                    rewrite_raw,
                    token_mode=token_mode,
                    inline_only=True,
                    defined_refs=defined_refs,
                )
            extra_suffix = (
                ("\n\n" if not suffix else "")
                + "".join(f"[{sn}]: x\n" for sn in extra_norms)
                if extra_norms
                else ""
            )
            probe_in = _join_within_limit(g_shadow, suffix, extra_suffix)
            lbl_prose = _probe_native_prose_spans(probe_in)
            lbl_gaps = _complement_spans(len(probe_in), lbl_prose)
            glim = len(guarded)
            parts: list[str] = []
            p_idx = 0
            g_idx = 0
            cur = 0
            while cur < glim:
                if p_idx < len(lbl_prose) and lbl_prose[p_idx][0] == cur:
                    ps, pe, _ = lbl_prose[p_idx]
                    p_idx += 1
                    pe_clamped = min(pe, glim)
                    clean_seg = _strip_guard_range(guarded, ps, pe_clamped, gspans)
                    parts.append(rewrite_raw(clean_seg))
                    cur = pe_clamped
                elif g_idx < len(lbl_gaps) and lbl_gaps[g_idx][0] == cur:
                    gs, ge = lbl_gaps[g_idx]
                    g_idx += 1
                    ge_clamped = min(ge, glim)
                    clean_seg = _strip_guard_range(guarded, gs, ge_clamped, gspans)
                    parts.append(
                        _rewrite_inline_extensions(
                            clean_seg,
                            inline_code=inline_code,
                            links=links,
                            rewrite_raw=rewrite_raw,
                            rewrite_label=rewrite_label,
                            restore_tokens=True,
                            defined_refs=defined_refs,
                            defined_refs_restored=defined_refs_restored,
                            _depth=depth,
                        )
                    )
                    cur = ge_clamped
                else:
                    parts.append(guarded[cur])
                    cur += 1
            return "".join(parts)

        # Veil / redact path: guard line 0 ONLY so line 0 never forms a block while continuation lines stay intact
        guarded, guard, _ = _apply_line0_guard(label_raw)
        if not _fits_native_limit(guarded):
            if _fits_native_limit(label_raw):
                guarded, guard = label_raw, ""
            else:
                return eff_raw(label_raw)
        suffix = _referenced_def_suffix(label_raw, defined_refs, include_links=is_image)
        native_in = _join_within_limit(guarded, suffix)
        used_suffix = suffix if native_in != guarded else ""
        updated = _rewrite_native(
            native_in,
            edit,
            whole=whole,
            grouped_veiler=grouped_veiler,
            restore_tokens=False,
            polisher=None,
            token_mode=token_mode,
            strip_guard=guard,
            strip_guard_every=False,
        )
        if used_suffix and updated.endswith(used_suffix):
            updated = updated[: -len(used_suffix)]
        if guard:
            updated = _strip_line0_guard(updated, guard)
        # Now handle nested inline code / autolinks / nested images ONLY inside `label_raw`'s gaps,
        # stripping `guard2` by exact span offsets BEFORE passing to `_rewrite_inline_extensions`!
        if "`" in updated or "[" in updated or "<" in updated:
            g2, _, gspans2 = _apply_line0_guard(updated)
            if not _fits_native_limit(g2):
                if _fits_native_limit(updated):
                    g2, gspans2 = updated, []
                else:
                    return _rewrite_inline_extensions(
                        updated,
                        inline_code=inline_code,
                        links=links,
                        rewrite_raw=eff_raw,
                        rewrite_label=eff_lbl,
                        restore_tokens=False,
                        defined_refs=defined_refs,
                        _depth=depth,
                    )
            suffix2 = _referenced_def_suffix(updated, defined_refs, include_links=is_image)
            probe_in = _join_within_limit(g2, suffix2)
            l_prose = _probe_native_prose_spans(probe_in)
            l_gaps = _complement_spans(len(probe_in), l_prose)
            glim = len(g2)
            parts2: list[str] = []
            pi = gi = cur = 0
            while cur < glim:
                if pi < len(l_prose) and l_prose[pi][0] == cur:
                    ps, pe, _ = l_prose[pi]
                    pi += 1
                    pe_c = min(pe, glim)
                    parts2.append(_strip_guard_range(probe_in, ps, pe_c, gspans2))
                    cur = pe_c
                elif gi < len(l_gaps) and l_gaps[gi][0] == cur:
                    gs, ge = l_gaps[gi]
                    gi += 1
                    ge_c = min(ge, glim)
                    clean_seg = _strip_guard_range(probe_in, gs, ge_c, gspans2)
                    parts2.append(
                        _rewrite_inline_extensions(
                            clean_seg,
                            inline_code=inline_code,
                            links=links,
                            rewrite_raw=eff_raw,
                            rewrite_label=eff_lbl,
                            restore_tokens=False,
                            defined_refs=defined_refs,
                            _depth=depth,
                        )
                    )
                    cur = ge_c
                else:
                    parts2.append(probe_in[cur])
                    cur += 1
            return "".join(parts2)
        return updated

    def rewrite_gfm_cell(cell_text: str) -> str:
        lead = len(cell_text) - len(cell_text.lstrip(" \t"))
        trail = len(cell_text) - len(cell_text.rstrip(" \t"))
        core = cell_text[lead : len(cell_text) - trail] if trail else cell_text[lead:]
        if not core:
            return cell_text
        if restore_tokens:
            guarded, _, gspans = _apply_line0_guard(core)
            if not _fits_native_limit(guarded):
                if _fits_native_limit(core):
                    guarded, gspans = core, []
                else:
                    return cell_text[:lead] + rewrite_raw(core) + (cell_text[len(cell_text) - trail :] if trail else "")
            suffix = _referenced_def_suffix(core, defined_refs, include_links=True)
            g_shadow = (
                _shadow_unveil_autolinks(guarded, rewrite_raw, token_mode=token_mode)
                if links
                else guarded
            )
            extra_norms: list[str] = []
            if links and defined_refs_restored:
                g_shadow, extra_norms = _shadow_unveil_ref_keys(
                    g_shadow,
                    defined_refs_restored,
                    rewrite_raw,
                    token_mode=token_mode,
                    inline_only=True,
                    defined_refs=defined_refs,
                )
            extra_suffix = (
                ("\n\n" if not suffix else "")
                + "".join(f"[{sn}]: x\n" for sn in extra_norms)
                if extra_norms
                else ""
            )
            probe_in = _join_within_limit(g_shadow, suffix, extra_suffix)
            c_prose = _probe_native_prose_spans(probe_in)
            c_gaps = _complement_spans(len(probe_in), c_prose)
            glim = len(guarded)
            parts: list[str] = []
            pi = gi = cur = 0
            while cur < glim:
                if pi < len(c_prose) and c_prose[pi][0] == cur:
                    ps, pe, _ = c_prose[pi]
                    pi += 1
                    pe_c = min(pe, glim)
                    clean_seg = _strip_guard_range(guarded, ps, pe_c, gspans)
                    parts.append(rewrite_raw(clean_seg))
                    cur = pe_c
                elif gi < len(c_gaps) and c_gaps[gi][0] == cur:
                    gs, ge = c_gaps[gi]
                    gi += 1
                    ge_c = min(ge, glim)
                    clean_seg = _strip_guard_range(guarded, gs, ge_c, gspans)
                    parts.append(
                        _rewrite_inline_extensions(
                            clean_seg,
                            inline_code=inline_code,
                            links=links,
                            rewrite_raw=rewrite_raw,
                            rewrite_label=rewrite_label,
                            restore_tokens=True,
                            defined_refs=defined_refs,
                            defined_refs_restored=defined_refs_restored,
                        )
                    )
                    cur = ge_c
                else:
                    parts.append(guarded[cur])
                    cur += 1
            return cell_text[:lead] + "".join(parts) + (cell_text[len(cell_text) - trail :] if trail else "")

        guarded, guard, _ = _apply_line0_guard(core)
        if not _fits_native_limit(guarded):
            if _fits_native_limit(core):
                guarded, guard = core, ""
            else:
                return cell_text[:lead] + rewrite_raw(core) + (cell_text[len(cell_text) - trail :] if trail else "")
        suffix = _referenced_def_suffix(core, defined_refs, include_links=True)
        native_in = _join_within_limit(guarded, suffix)
        used_suffix = suffix if native_in != guarded else ""
        updated = _rewrite_native(
            native_in,
            edit,
            whole=whole,
            grouped_veiler=grouped_veiler,
            restore_tokens=False,
            polisher=None,
            token_mode=token_mode,
            strip_guard=guard,
            strip_guard_every=False,
        )
        if used_suffix and updated.endswith(used_suffix):
            updated = updated[: -len(used_suffix)]
        if guard:
            updated = _strip_line0_guard(updated, guard)
        if (inline_code or links) and ("`" in updated or "[" in updated or "<" in updated):
            g2, _, gspans2 = _apply_line0_guard(updated)
            if not _fits_native_limit(g2):
                if _fits_native_limit(updated):
                    g2, gspans2 = updated, []
                else:
                    updated = _rewrite_inline_extensions(
                        updated,
                        inline_code=inline_code,
                        links=links,
                        rewrite_raw=rewrite_raw,
                        rewrite_label=rewrite_label,
                        restore_tokens=False,
                        defined_refs=defined_refs,
                    )
                    return cell_text[:lead] + updated + (cell_text[len(cell_text) - trail :] if trail else "")
            suffix2 = _referenced_def_suffix(updated, defined_refs, include_links=True)
            probe_in = _join_within_limit(g2, suffix2)
            c_prose = _probe_native_prose_spans(probe_in)
            c_gaps = _complement_spans(len(probe_in), c_prose)
            glim = len(g2)
            parts2: list[str] = []
            pi = gi = cur = 0
            while cur < glim:
                if pi < len(c_prose) and c_prose[pi][0] == cur:
                    ps, pe, _ = c_prose[pi]
                    pi += 1
                    pe_c = min(pe, glim)
                    parts2.append(_strip_guard_range(probe_in, ps, pe_c, gspans2))
                    cur = pe_c
                elif gi < len(c_gaps) and c_gaps[gi][0] == cur:
                    gs, ge = c_gaps[gi]
                    gi += 1
                    ge_c = min(ge, glim)
                    clean_seg = _strip_guard_range(probe_in, gs, ge_c, gspans2)
                    parts2.append(
                        _rewrite_inline_extensions(
                            clean_seg,
                            inline_code=inline_code,
                            links=links,
                            rewrite_raw=rewrite_raw,
                            rewrite_label=rewrite_label,
                            restore_tokens=False,
                            defined_refs=defined_refs,
                        )
                    )
                    cur = ge_c
                else:
                    parts2.append(probe_in[cur])
                    cur += 1
            updated = "".join(parts2)
        return cell_text[:lead] + updated + (cell_text[len(cell_text) - trail :] if trail else "")

    def rewrite_gfm_row(row_body: str) -> str:
        return "".join(
            seg if is_pipe else rewrite_gfm_cell(seg)
            for seg, is_pipe in _split_gfm_cells(row_body)
        )

    # 3. Identify GFM tables (ONLY if `tables=True`), strictly respecting block_ranges and interrupters!
    table_ranges: list[tuple[int, int, int, int]] = []
    if tables:
        nlines = len(body_lines)
        li = 0
        while li + 1 < nlines:
            b0, e0 = body_lines[li]
            b1, e1 = body_lines[li + 1]
            s0 = line_starts[li]
            s1 = line_starts[li + 1]
            e0_pos = s0 + len(b0) + len(e0)
            e1_pos = s1 + len(b1) + len(e1)
            if (
                "|" in b0
                and "|" in b1
                and _GFM_SEP_RE.match(b1)
                and not _line_overlaps_ranges(s0, e0_pos, block_ranges)
                and not _line_overlaps_ranges(s1, e1_pos, block_ranges)
                and not _is_gfm_block_interrupter(
                    b0, line_ctx.list_indents[li], full_body=body, line_start=s0
                )
            ):
                end_li = li + 2
                while end_li < nlines:
                    bj, ej = body_lines[end_li]
                    sj = line_starts[end_li]
                    ej_pos = sj + len(bj) + len(ej)
                    if (
                        not bj.strip(" \t")
                        or "|" not in bj
                        or _line_overlaps_ranges(sj, ej_pos, block_ranges)
                        or _is_gfm_block_interrupter(
                            bj, line_ctx.list_indents[end_li], full_body=body, line_start=sj
                        )
                    ):
                        break
                    end_li += 1
                t_end = line_starts[end_li - 1] + len(body_lines[end_li - 1][0]) + len(body_lines[end_li - 1][1])
                table_ranges.append((s0, t_end, li, end_li))
                li = end_li
                continue
            li += 1

    # 4. On `unveil` (`restore_tokens=True`), restore symmetrically across exact prose_spans, gaps, and tables!
    if restore_tokens:
        # Exact placeholder spans `(ph_start, ph_end, fl, el)` in `work_body` -> ZERO `.find()` on restored output!
        u_ph_spans: list[tuple[int, int, int, int]] = []
        if table_ranges:
            u_table_tag = _pick_unique_table_tag(body, span_veiler)
            u_parts: list[str] = []
            u_cursor = 0
            work_off = 0
            for idx_t, (ts, te, fl, el) in enumerate(table_ranges):
                chunk = body[u_cursor:ts]
                u_parts.append(chunk)
                work_off += len(chunk)
                prev_eol = body_lines[fl - 1][1] if fl > 0 else ""
                end_eol = body_lines[el - 1][1]
                tbl_ci = line_ctx.list_indents[fl] if not line_ctx.paths[fl] else 0
                tbl_lead = (
                    (" " * tbl_ci)
                    if (tbl_ci > 0 and _visual_indent(body_lines[fl][0]) >= tbl_ci)
                    else ""
                )
                extra_before = (
                    ("\r" if prev_eol == "\r" else "\n")
                    if (fl > 0 and body_lines[fl - 1][0].strip(" \t") and line_ctx.in_para[fl - 1])
                    else ""
                )
                extra_blank = (
                    ("\r" if end_eol == "\r" else "\n")
                    if (el < len(body_lines) and body_lines[el][0].strip(" \t"))
                    else ""
                )
                ph = f"{extra_before}{tbl_lead}{u_table_tag}{idx_t}Z{end_eol}{extra_blank}"
                u_ph_spans.append((work_off, work_off + len(ph), fl, el))
                u_parts.append(ph)
                work_off += len(ph)
                u_cursor = te
            u_parts.append(body[u_cursor:])
            work_body = "".join(u_parts)
            work_lines = _split_lines(work_body)
            work_line_starts: list[int] = []
            wacc = 0
            for b, e in work_lines:
                work_line_starts.append(wacc)
                wacc += len(b) + len(e)
            work_probe_in = (
                _shadow_unveil_autolinks(work_body, rewrite_raw, token_mode=token_mode)
                if links
                else work_body
            )
            work_probe_lines = _split_lines(work_probe_in) if work_probe_in is not work_body else work_lines
            work_ctx = _compute_line_context(
                work_probe_lines, full_text=work_probe_in, line_starts=work_line_starts
            )
            work_prose = _probe_native_prose_spans(work_probe_in, classify_prose=False)
            work_gaps = _complement_spans(len(work_body), work_prose)
            defined_refs.clear()
            defined_refs_restored.clear()
            work_shadow_prefix = _pick_unique_shadow_prefix(work_body) if links else "vkr"
            for gs, ge in work_gaps:
                _scan_or_rewrite_gap(
                    work_body[gs:ge],
                    gap_start=gs,
                    at_line_start=(gs == 0 or work_body[gs - 1] in ("\n", "\r")),
                    line_starts=work_line_starts,
                    full_lines=work_lines,
                    line_ctx=work_ctx,
                    code_blocks=code_blocks,
                    inline_code=inline_code,
                    links=links,
                    rewrite_raw=rewrite_raw,
                    rewrite_label=None,
                    restore_tokens=True,
                    defined_refs=defined_refs,
                    collect_only=True,
                    whole=whole,
                    edit=edit,
                    span_veiler=span_veiler,
                    token_mode=token_mode,
                    defined_refs_restored=defined_refs_restored,
                    shadow_tag_prefix=work_shadow_prefix,
                )
            if links and defined_refs_restored:
                work_prose = _probe_with_unveil_shadows(
                    work_body,
                    rewrite_raw,
                    defined_refs_restored,
                    links=True,
                    classify_prose=False,
                    token_mode=token_mode,
                    defined_refs=defined_refs,
                    line_ctx=work_ctx,
                )
                work_gaps = _complement_spans(len(work_body), work_prose)
        else:
            work_body = body
            work_lines = body_lines
            work_line_starts = line_starts
            work_ctx = line_ctx
            if links and defined_refs_restored:
                work_prose = _probe_with_unveil_shadows(
                    work_body,
                    rewrite_raw,
                    defined_refs_restored,
                    links=True,
                    classify_prose=use_polisher,
                    token_mode=token_mode,
                    defined_refs=defined_refs,
                    line_ctx=work_ctx,
                )
                work_gaps = _complement_spans(len(work_body), work_prose)
            else:
                work_prose = prose_spans
                work_gaps = gaps

        out_parts: list[str] = []
        p_idx = 0
        g_idx = 0
        ph_idx = 0
        cur = 0
        nwork = len(work_body)
        while cur < nwork:
            if ph_idx < len(u_ph_spans) and cur == u_ph_spans[ph_idx][0]:
                _, ph_end, fl, el = u_ph_spans[ph_idx]
                ph_idx += 1
                out_parts.append(rewrite_gfm_row(body_lines[fl][0]) + body_lines[fl][1])
                out_parts.append(body_lines[fl + 1][0] + body_lines[fl + 1][1])
                for r_li in range(fl + 2, el):
                    out_parts.append(rewrite_gfm_row(body_lines[r_li][0]) + body_lines[r_li][1])
                cur = ph_end
                while p_idx < len(work_prose) and work_prose[p_idx][1] <= cur:
                    p_idx += 1
                while g_idx < len(work_gaps) and work_gaps[g_idx][1] <= cur:
                    g_idx += 1
                continue

            next_ph_start = u_ph_spans[ph_idx][0] if ph_idx < len(u_ph_spans) else nwork

            if p_idx < len(work_prose) and work_prose[p_idx][0] <= cur < work_prose[p_idx][1]:
                ps, pe, line_alone = work_prose[p_idx]
                seg_end = min(pe, next_ph_start)
                seg = work_body[cur:seg_end]
                edits = _merge_restore_edits(seg, edit)
                if edits:
                    if use_polisher and polisher is not None and line_alone and cur == ps and seg_end == pe:
                        out_parts.append(polisher._polish(_trace_restoration(seg, edits)))
                    else:
                        out_parts.append(apply_edits(seg, edits))
                else:
                    out_parts.append(seg)
                cur = seg_end
                if cur >= pe:
                    p_idx += 1
                continue

            if g_idx < len(work_gaps) and work_gaps[g_idx][0] <= cur < work_gaps[g_idx][1]:
                gs, ge = work_gaps[g_idx]
                seg_end = min(ge, next_ph_start)
                out_parts.append(
                    _scan_or_rewrite_gap(
                        work_body[cur:seg_end],
                        gap_start=cur,
                        at_line_start=(cur == 0 or work_body[cur - 1] in ("\n", "\r")),
                        line_starts=work_line_starts,
                        full_lines=work_lines,
                        line_ctx=work_ctx,
                        code_blocks=code_blocks,
                        inline_code=inline_code,
                        links=links,
                        rewrite_raw=rewrite_raw,
                        rewrite_label=rewrite_label,
                        restore_tokens=True,
                        defined_refs=defined_refs,
                        whole=whole,
                        edit=edit,
                        span_veiler=span_veiler,
                        token_mode=token_mode,
                        defined_refs_restored=defined_refs_restored,
                    )
                )
                cur = seg_end
                if cur >= ge:
                    g_idx += 1
                continue

            out_parts.append(work_body[cur])
            cur += 1

        return fm_out + "".join(out_parts)

    # 5. On `veil` / `redact` (`restore_tokens=False`):
    table_tag = ""
    # Each entry: (tag_str, extra_before, tbl_lead, end_eol, extra_blank, fl, el)
    table_placeholders: list[tuple[str, str, str, str, str, int, int]] = []
    if table_ranges:
        table_tag = _pick_unique_table_tag(body, span_veiler)
        body_parts: list[str] = []
        cursor = 0
        for idx_t, (ts, te, fl, el) in enumerate(table_ranges):
            body_parts.append(body[cursor:ts])
            prev_eol = body_lines[fl - 1][1] if fl > 0 else ""
            end_eol = body_lines[el - 1][1]
            tbl_ci = line_ctx.list_indents[fl] if not line_ctx.paths[fl] else 0
            tbl_lead = (
                (" " * tbl_ci)
                if (tbl_ci > 0 and _visual_indent(body_lines[fl][0]) >= tbl_ci)
                else ""
            )
            extra_before = (
                ("\r" if prev_eol == "\r" else "\n")
                if (fl > 0 and body_lines[fl - 1][0].strip(" \t") and line_ctx.in_para[fl - 1])
                else ""
            )
            extra_blank = (
                ("\r" if end_eol == "\r" else "\n")
                if (el < len(body_lines) and body_lines[el][0].strip(" \t"))
                else ""
            )
            tag_str = f"{table_tag}{idx_t}Z"
            ph = f"{extra_before}{tbl_lead}{tag_str}{end_eol}{extra_blank}"
            table_placeholders.append((tag_str, extra_before, tbl_lead, end_eol, extra_blank, fl, el))
            body_parts.append(ph)
            cursor = te
        body_parts.append(body[cursor:])
        body_for_native = "".join(body_parts)
    else:
        body_for_native = body

    ph_re: re.Pattern[str] | None = None
    if table_placeholders:
        ph_re = re.compile(re.escape(table_tag) + r"[0-9]+Z")
        body_after_prose = _rewrite_native_skipping_placeholders(
            body_for_native,
            edit,
            whole=whole,
            grouped_veiler=grouped_veiler,
            token_mode=token_mode,
            ph_re=ph_re,
        )
    else:
        body_after_prose = _rewrite_native(
            body_for_native,
            edit,
            whole=whole,
            grouped_veiler=grouped_veiler,
            restore_tokens=False,
            polisher=None,
            token_mode=token_mode,
        )

    post_prose = _probe_native_prose_spans(body_after_prose)
    post_gaps = _complement_spans(len(body_after_prose), post_prose)
    post_lines = _split_lines(body_after_prose)
    post_line_starts: list[int] = []
    pacc = 0
    for b, e in post_lines:
        post_line_starts.append(pacc)
        pacc += len(b) + len(e)
    post_ctx = _compute_line_context(
        post_lines, full_text=body_after_prose, line_starts=post_line_starts
    )
    # Locate exact placeholder intervals `(ph_start, ph_end, fl, el)` in `body_after_prose` from `post_prose`
    # so GFM table substitution NEVER calls `.find()` on rewritten output!
    post_ph_spans: list[tuple[int, int, int, int]] = []
    if table_placeholders:
        for gs, ge in post_gaps:
            _scan_or_rewrite_gap(
                body_after_prose[gs:ge],
                gap_start=gs,
                at_line_start=(gs == 0 or body_after_prose[gs - 1] in ("\n", "\r")),
                line_starts=post_line_starts,
                full_lines=post_lines,
                line_ctx=post_ctx,
                code_blocks=code_blocks,
                inline_code=inline_code,
                links=links,
                rewrite_raw=rewrite_raw,
                rewrite_label=None,
                restore_tokens=False,
                defined_refs=defined_refs,
                collect_only=True,
                whole=whole,
            )
        ph_by_tag = {item[0]: item for item in table_placeholders}
        for ps, pe, _ in post_prose:
            seg_tag = body_after_prose[ps:pe]
            info = ph_by_tag.pop(seg_tag, None)
            if info is not None:
                _, ex_b, t_lead, e_eol, ex_a, fl, el = info
                post_ph_spans.append(
                    (ps - len(ex_b) - len(t_lead), pe + len(e_eol) + len(ex_a), fl, el)
                )

    out_chunks: list[str] = []
    pi = gi = phi = cur = 0
    npost = len(body_after_prose)
    while cur < npost:
        if phi < len(post_ph_spans) and cur == post_ph_spans[phi][0]:
            _, ph_end, fl, el = post_ph_spans[phi]
            phi += 1
            out_chunks.append(rewrite_gfm_row(body_lines[fl][0]) + body_lines[fl][1])
            out_chunks.append(body_lines[fl + 1][0] + body_lines[fl + 1][1])
            for r_li in range(fl + 2, el):
                out_chunks.append(rewrite_gfm_row(body_lines[r_li][0]) + body_lines[r_li][1])
            cur = ph_end
            while pi < len(post_prose) and post_prose[pi][1] <= cur:
                pi += 1
            while gi < len(post_gaps) and post_gaps[gi][1] <= cur:
                gi += 1
            continue

        next_ph_s = post_ph_spans[phi][0] if phi < len(post_ph_spans) else npost

        if pi < len(post_prose) and post_prose[pi][0] <= cur < post_prose[pi][1]:
            _, pe, _ = post_prose[pi]
            seg_end = min(pe, next_ph_s)
            out_chunks.append(body_after_prose[cur:seg_end])
            cur = seg_end
            if cur >= pe:
                pi += 1
            continue

        if gi < len(post_gaps) and post_gaps[gi][0] <= cur < post_gaps[gi][1]:
            _, ge = post_gaps[gi]
            seg_end = min(ge, next_ph_s)
            out_chunks.append(
                _scan_or_rewrite_gap(
                    body_after_prose[cur:seg_end],
                    gap_start=cur,
                    at_line_start=(cur == 0 or body_after_prose[cur - 1] in ("\n", "\r")),
                    line_starts=post_line_starts,
                    full_lines=post_lines,
                    line_ctx=post_ctx,
                    code_blocks=code_blocks,
                    inline_code=inline_code,
                    links=links,
                    rewrite_raw=rewrite_raw,
                    rewrite_label=rewrite_label,
                    restore_tokens=False,
                    defined_refs=defined_refs,
                    whole=whole,
                    edit=edit,
                    span_veiler=span_veiler,
                    token_mode=token_mode,
                )
            )
            cur = seg_end
            if cur >= ge:
                gi += 1
            continue

        out_chunks.append(body_after_prose[cur])
        cur += 1

    return fm_out + "".join(out_chunks)


def _rewrite_native_skipping_placeholders(
    source: str,
    edit: EditText,
    *,
    whole: bool,
    grouped_veiler: _Pseudonymizer | None,
    token_mode: TokenMode,
    ph_re: re.Pattern[str],
) -> str:
    native = _native_formats.load()
    if grouped_veiler is not None:
        try:
            rewrite_groups = native.rewrite_markdown_groups
        except AttributeError:
            raise ImportError(
                "Markdown detection needs the veilkit-native-formats wheel released with this Veilkit version: "
                + _native_formats.install_hint("veilkit-native-formats")
            ) from None

        def group_cb(parts: list[str]) -> list[str] | None:
            if len(parts) == 1 and ph_re.fullmatch(parts[0]):
                return None
            return _veil_group(grouped_veiler, parts)

        return rewrite_groups(source, group_cb)

    def prose_cb(text: str) -> str | None:
        if ph_re.fullmatch(text):
            return None
        left, right = _prose_bounds(text) if whole else (0, len(text))
        edits = [
            (left + s, left + e, _markdown_token(tok, token_mode))
            for s, e, tok in edit(text[left:right], whole)
        ]
        return apply_edits(text, edits) if edits else None

    return native.rewrite_markdown(source, prose_cb)


def _rewrite(
    data: bytes,
    edit: EditText,
    *,
    whole: bool = False,
    grouped_veiler: _Pseudonymizer | None = None,
    restore_tokens: bool = False,
    polisher: ProsePolisher | None = None,
    token_mode: TokenMode = "key",
    code_blocks: bool = False,
    inline_code: bool = False,
    links: bool = False,
    tables: bool = False,
    frontmatter: bool = False,
    surface_veiler: _Pseudonymizer | None = None,
) -> bytes:
    if len(data) > _LIMIT:
        raise ValueError("Markdown exceeds the 16 MiB input limit")
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Markdown must be valid UTF-8") from None

    any_ext = code_blocks or inline_code or links or tables or frontmatter
    if any_ext:
        rewritten = _rewrite_extended(
            source,
            edit,
            whole=whole,
            grouped_veiler=grouped_veiler,
            span_veiler=surface_veiler,
            restore_tokens=restore_tokens,
            polisher=polisher,
            token_mode=token_mode,
            code_blocks=code_blocks,
            inline_code=inline_code,
            links=links,
            tables=tables,
            frontmatter=frontmatter,
        )
    else:
        rewritten = _rewrite_native(
            source,
            edit,
            whole=whole,
            grouped_veiler=grouped_veiler,
            restore_tokens=restore_tokens,
            polisher=polisher,
            token_mode=token_mode,
        )

    if (
        any_ext
        and surface_veiler is not None
        and surface_veiler._session is None
        and not restore_tokens
        and not getattr(surface_veiler, "_is_redactor", False)
        and surface_veiler.token_mode != "length"
        and len(surface_veiler.entries) > surface_veiler._initial_count
    ):
        enabled = list(
            _enabled_surface_names(
                code_blocks=code_blocks,
                inline_code=inline_code,
                links=links,
                tables=tables,
                frontmatter=frontmatter,
            )
        )
        first = surface_veiler.entries[surface_veiler._initial_count]
        if first.transform is None:
            surface_veiler.entries[surface_veiler._initial_count] = KeysetEntry(
                ordinal=first.ordinal,
                original=first.original,
                kind=first.kind,
                data_type=first.data_type,
                token=first.token,
                transform={"op": "markdown_surfaces", "surfaces": enabled},
            )

    output = rewritten.encode("utf-8")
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
    policy: Policy | None = None,
    mode: MaskMode = "detect",
    token_mode: TokenMode | None = None,
    token_profile: TokenProfile | None = None,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
    code_blocks: bool = False,
    inline_code: bool = False,
    links: bool = False,
    tables: bool = False,
    frontmatter: bool = False,
) -> VeiledFile:
    """Replace detected spans in prose and opt-in extended Markdown surfaces."""
    _validate_ext_flags(
        code_blocks=code_blocks,
        inline_code=inline_code,
        links=links,
        tables=tables,
        frontmatter=frontmatter,
    )
    whole = _whole_mode(mode)
    veiler = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        token_mode=token_mode,
        token_profile=token_profile,
        preserve_newlines=preserve_newlines,
        width=width,
        detector=detector,
        allowlist=allowlist,
        session=_extract_session(store),
    )
    grouped = None if whole else veiler
    result = _veil_file(
        data,
        store,
        partial(
            _rewrite,
            whole=whole,
            grouped_veiler=grouped,
            token_mode=veiler.token_mode,
            code_blocks=code_blocks,
            inline_code=inline_code,
            links=links,
            tables=tables,
            frontmatter=frontmatter,
            surface_veiler=veiler,
        ),
        veiler,
        kind="markdown",
    )
    enabled = _enabled_surface_names(
        code_blocks=code_blocks,
        inline_code=inline_code,
        links=links,
        tables=tables,
        frontmatter=frontmatter,
    )
    covered = _normalize_surface_items(("prose", *enabled))
    omitted = _normalize_surface_items(
        tuple(name for name in _ALL_EXT_SURFACES if name not in enabled)
    )
    report = SurfaceReport(covered=covered, omitted=omitted)
    return replace(result, surface_report=report)


def redact(
    data: bytes,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    mode: MaskMode = "detect",
    style: RedactStyle = "length",
    label: str | None = None,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
    code_blocks: bool = False,
    inline_code: bool = False,
    links: bool = False,
    tables: bool = False,
    frontmatter: bool = False,
) -> bytes:
    """One-way redact prose and opt-in extended Markdown surfaces without a keyset store."""
    _validate_ext_flags(
        code_blocks=code_blocks,
        inline_code=inline_code,
        links=links,
        tables=tables,
        frontmatter=frontmatter,
    )
    whole = _whole_mode(mode)
    redactor = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        token_mode="length",
        preserve_newlines=preserve_newlines,
        width=width,
        redact_style=style,
        redact_label=label,
        detector=detector,
        allowlist=allowlist,
    )
    grouped = None if whole else redactor
    return _redact_file(
        data,
        partial(
            _rewrite,
            whole=whole,
            grouped_veiler=grouped,
            token_mode="length",
            code_blocks=code_blocks,
            inline_code=inline_code,
            links=links,
            tables=tables,
            frontmatter=frontmatter,
            surface_veiler=redactor,
        ),
        redactor,
        kind="markdown",
    )


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    polisher: ProsePolisher | None = None,
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
    code_blocks: bool | None = None,
    inline_code: bool | None = None,
    links: bool | None = None,
    tables: bool | None = None,
    frontmatter: bool | None = None,
) -> bytes:
    """Restore known tokens in Markdown prose and any opted-in extended surfaces.

    When surface flags are omitted (``None``), single-shot keysets automatically
    restore the extended surfaces recorded during ``markdown.veil``; for shared
    ``VeilSession`` keysets, pass the matching surface flags explicitly so each
    file keeps its own surface boundaries.
    """
    _validate_ext_flags(
        code_blocks=code_blocks,
        inline_code=inline_code,
        links=links,
        tables=tables,
        frontmatter=frontmatter,
        allow_none=True,
    )
    if token_mode == "length" and polisher is not None:
        raise ValueError("Markdown polishing requires token_mode='key' or 'semantic'")
    resolved_mode, _ = _resolve_token_profile(token_mode, token_profile)
    if resolved_mode == "length":
        return _load_length_document(data, keyset_id, store, "markdown")

    try:
        record = _load_keyset_record(keyset_id, store)
    except KeysetNotFoundError:
        if token_mode == "key" and token_profile is None:
            try:
                restored = _load_length_document(data, keyset_id, store, "markdown")
            except KeysetNotFoundError:
                pass
            else:
                if polisher is not None:
                    raise ValueError(
                        "Markdown polishing requires token_mode='key' or 'semantic'"
                    )
                return restored
        raise
    if record.token_mode == "length":
        if polisher is not None:
            raise ValueError("Markdown polishing requires token_mode='key' or 'semantic'")
        return _load_length_document(data, keyset_id, store, "markdown")

    recorded: set[str] = set()
    if not record.shared:
        for entry in record.entries:
            if (
                entry.transform is not None
                and entry.transform.get("op") == "markdown_surfaces"
                and isinstance(entry.transform.get("surfaces"), list)
            ):
                recorded.update(
                    s for s in entry.transform["surfaces"] if isinstance(s, str)
                )

    eff_code_blocks = (
        code_blocks if code_blocks is not None else ("code_blocks" in recorded)
    )
    eff_inline_code = (
        inline_code if inline_code is not None else ("inline_code" in recorded)
    )
    eff_links = links if links is not None else ("link_urls" in recorded)
    eff_tables = tables if tables is not None else ("tables" in recorded)
    eff_frontmatter = (
        frontmatter if frontmatter is not None else ("frontmatter" in recorded)
    )

    eff_token_mode, _ = _effective_unveil_mode(record, token_mode, token_profile)
    return _unveil_file(
        data,
        keyset_id,
        store,
        partial(
            _rewrite,
            restore_tokens=True,
            polisher=polisher,
            token_mode=eff_token_mode,
            code_blocks=eff_code_blocks,
            inline_code=eff_inline_code,
            links=eff_links,
            tables=eff_tables,
            frontmatter=eff_frontmatter,
        ),
        kind="markdown",
        token_mode=token_mode,
        token_profile=token_profile,
    )
