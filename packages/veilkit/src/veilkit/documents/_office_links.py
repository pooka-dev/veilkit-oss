"""Reversible masking of user values in external Office relationship targets."""

import hashlib
import json
import re
from bisect import bisect_left
from urllib.parse import quote, unquote, unquote_to_bytes

from .._detection import _TOKEN
from .._edits import apply_edits
from .._keyset_store import KeysetRecord
from .._tokens import _semantic_pattern, _semantic_scope

_EXTERNAL = re.compile(r"^(?:mailto:|https?://[^/?#]+)", re.IGNORECASE)
_ESCAPES = re.compile(r"(?:%[0-9a-fA-F]{2})+")
_UNICODE_ESCAPE = re.compile(r"%u[0-9a-f]{4}", re.IGNORECASE | re.ASCII)
_IDN = re.compile(r"(?<![a-z0-9-])xn--[a-z0-9-]*", re.ASCII | re.IGNORECASE)
_MAX_ESCAPE_LAYERS = 4
_PERCENT_ENCODINGS = ("cp949", "utf-8")
_WESTERN_ENCODINGS = ("latin-1", "cp1252")


def _decode_western(raw, encoding):
    try:
        return raw.decode(encoding), encoding
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"


def _decode_run(raw, following, preferred):
    if raw.isascii():
        return raw.decode("ascii"), "ascii"
    if preferred in _WESTERN_ENCODINGS:
        return _decode_western(raw, preferred)
    other = "utf-8" if preferred == "cp949" else "cp949"
    for encoding in (preferred, other):
        # CP949 can use an unescaped ASCII letter as a trailing byte.
        encoded = raw
        if encoding == "cp949" and following.isascii() and following.isalpha():
            encoded += following.encode("ascii")
        try:
            return encoded.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    text, encoding = _decode_western(raw, "cp1252")
    if any(
        (ord(char) < 0x20 and char not in "\t\r\n") or 0x7F <= ord(char) <= 0x9F
        for char in text
    ):
        raise ValueError("Cannot inspect non-text percent escapes in an external link")
    return text, encoding


def _decode_percent(text, positions, runs, preferred):
    parts = []
    mapped = [positions[0]]
    cursor = 0
    for start, raw in runs:
        parts.append(text[cursor:start])
        mapped.extend(positions[cursor + 1 : start + 1])
        escaped_end = start + 3 * len(raw)
        following = text[escaped_end : escaped_end + 1]
        run, encoding = _decode_run(raw, following, preferred)
        parts.append(run)
        if encoding == "ascii" or encoding in _WESTERN_ENCODINGS:
            cursor = escaped_end
            mapped.extend(positions[start + 3 : cursor + 1 : 3])
            continue
        cursor = start
        for char in run:
            cursor = min(cursor + 3 * len(char.encode(encoding)), escaped_end + 1)
            mapped.append(positions[cursor])
    parts.append(text[cursor:])
    mapped.extend(positions[cursor + 1 :])
    return "".join(parts), mapped


def _percent_views(text, positions, runs):
    if any(b"\x00" in raw for _, raw in runs):
        raise ValueError("Cannot inspect a percent-encoded NUL in an external link")
    utf8 = _decode_percent(text, positions, runs, "utf-8")
    if all(raw.isascii() for _, raw in runs):
        return (utf8,)
    # Prefer UTF-8 when several views match the same source range.
    views = []
    for encoding in (*_WESTERN_ENCODINGS, "cp949"):
        view = _decode_percent(text, positions, runs, encoding)
        if view != utf8 and view not in views:
            views.append(view)
    return (*views, utf8)


def _idn_view(text, positions):
    # Punycode maps an entire DNS label. Its interior has no reversible
    # character offsets, so a partial-label match must be rejected.
    parts = []
    mapped = [positions[0]]
    cursor = 0
    for match in _IDN.finditer(text):
        if len(match[0]) > 63:
            raise ValueError("Cannot inspect an oversized punycode label in an external link")
        try:
            label = match[0][4:].lower().encode("ascii").decode("punycode")
        except UnicodeError:
            raise ValueError(
                "Cannot inspect an invalid punycode label in an external link"
            ) from None
        if not label or not label.isprintable():
            raise ValueError("Cannot inspect an invalid punycode label in an external link")
        parts.extend((text[cursor : match.start()], label))
        mapped.extend(positions[cursor + 1 : match.start() + 1])
        mapped.extend([None] * (len(label) - 1))
        mapped.append(positions[match.end()])
        cursor = match.end()
    parts.append(text[cursor:])
    mapped.extend(positions[cursor + 1 :])
    return "".join(parts), mapped


def _display_views(text, positions):
    yield text, positions
    if _IDN.search(text):
        yield _idn_view(text, positions)


def _plain_slices(text, decoded, positions, mapped, extra_token=None):
    # Scan raw URI spellings outside tokens which are visible after decoding.
    spans = [(match.start(), match.end()) for match in _TOKEN.finditer(decoded)]
    if extra_token is not None:
        spans.extend((match.start(), match.end()) for match in extra_token.finditer(decoded))
        spans.sort()
    cursor = 0
    for left, right in spans:
        stop = bisect_left(positions, mapped[left], lo=cursor)
        if cursor < stop:
            yield cursor, stop
        cursor = bisect_left(positions, mapped[right], lo=stop)
    if cursor < len(text):
        yield cursor, len(text)


def _views(text, positions=None, layer=0, extra_token=None):
    """Yield candidate URI interpretations with boundaries in the exact target."""
    if positions is None:
        positions = range(len(text) + 1)
    if _UNICODE_ESCAPE.search(text):
        raise ValueError("Cannot inspect %u escapes in an external link")
    spellings = (text, text.replace("+", " ")) if "+" in text else (text,)
    runs = [(match.start(), unquote_to_bytes(match[0])) for match in _ESCAPES.finditer(text)]
    if not runs:
        for spelling in spellings:
            yield from _display_views(spelling, positions)
        return
    if layer == _MAX_ESCAPE_LAYERS:
        raise ValueError("External link exceeds the supported percent-encoding depth")
    decoded_views = _percent_views(text, positions, runs)
    decoded, mapped = decoded_views[0]
    # The ASCII token delimiters have the same offsets across decodings.
    for start, end in _plain_slices(text, decoded, positions, mapped, extra_token=extra_token):
        for spelling in spellings:
            yield from _display_views(spelling[start:end], positions[start : end + 1])
    for decoded, mapped in decoded_views:
        yield from _views(decoded, mapped, layer + 1, extra_token=extra_token)


def _overlap_value(spelling):
    values = set()
    for encodings in (_PERCENT_ENCODINGS, _WESTERN_ENCODINGS):
        for encoding in encodings:
            try:
                values.add(unquote(spelling, encoding=encoding, errors="strict"))
            except UnicodeDecodeError:
                continue
        if values:
            break
    if len(values) != 1:
        raise ValueError("Cannot decode overlapping values unambiguously in an external link target")
    return values.pop()


def _digest(target):
    return hashlib.sha256(target.encode("utf-8")).hexdigest()


def mask_target(target, member, identifier, repeats, issue, veiler):
    """Leave delimiters and unrelated percent escapes in their original spelling."""
    prefix = _EXTERNAL.match(target)
    hits = {}
    partial_escape_edges = set()
    extra_token = getattr(veiler, "extra_token_pattern", None)
    for view, boundaries in _views(target, extra_token=extra_token):
        for start, end in repeats(view):
            left, right = boundaries[start], boundaries[end]
            if left is None or right is None:
                raise ValueError("Cannot mask part of a punycode label in an external link target")
            if prefix is None:
                raise ValueError("Unsupported external link scheme or missing HTTP(S) authority")
            if left < prefix.end():
                raise ValueError(
                    "Cannot mask a known original in the external link scheme or authority"
                )
            for edge, raw_edge in ((start, left), (end, right)):
                for width in (1, 2):
                    if edge >= width and re.fullmatch(
                        r"%[0-9a-fA-F]{2}", view[edge - width : edge - width + 3]
                    ):
                        partial_escape_edges.add(raw_edge)
            hits[(left, right)] = view[start:end]
    if not hits:
        return target
    edits = []
    spelling = []
    shift = 0
    # One view may match the full decoded email while the literal URI
    # also matches its local part. Preserve the longest enclosing identity.
    merged = []
    for (left, right), original in sorted(hits.items(), key=lambda item: (item[0][0], -item[0][1])):
        if merged and left < merged[-1][1]:
            if right > merged[-1][1]:
                start = merged[-1][0]
                merged[-1] = (start, right, _overlap_value(target[start:right]))
        else:
            merged.append((left, right, original))
    for left, right, original in merged:
        if left in partial_escape_edges or right in partial_escape_edges:
            raise ValueError("Cannot mask part of a percent escape in an external link target")
        replacement = quote(issue(original), safe="")
        edits.append((left, right, replacement))
        spelling.append((left + shift, left + shift + len(replacement), target[left:right]))
        shift += len(replacement) - (right - left)
    masked = apply_edits(target, edits)
    if veiler.token_mode in ("key", "semantic") and not getattr(
        veiler, "_is_redactor", False
    ):
        # Store only replaced spellings. The hash binds these offsets to the
        # exact candidate target; unrelated URL query parameters stay out of the vault.
        record = json.dumps([member, identifier, _digest(masked), spelling], ensure_ascii=False)
        veiler.ordinal(record, data_type="office_link")
    return masked


def check_target(target, check_plain, *, extra_token=None):
    for view, _ in _views(target, extra_token=extra_token):
        check_plain(view, False)


def restorer(keyset_id: str, saved: KeysetRecord, *, semantic_prefix: str = "VK"):
    records = {}
    for entry in saved.entries:
        if entry.data_type == "office_link":
            member, identifier, digest, edits = json.loads(entry.original)
            records[member, identifier, digest] = edits
    if not records:
        return None
    semantic_re = _semantic_pattern(semantic_prefix)
    scope = _semantic_scope(keyset_id)

    def restore(target, member, identifier):
        edits = records.get((member, identifier, _digest(target)))
        if edits is None:
            return target
        cursor = 0
        for start, end, spelling in edits:
            token = unquote(target[start:end])
            key_match = _TOKEN.fullmatch(token) and token.startswith(
                f"[[veilkit:{keyset_id}:"
            )
            sem_match = (m := semantic_re.fullmatch(token)) is not None and m[1] == scope
            if (
                not cursor <= start < end <= len(target)
                or not (key_match or sem_match)
                or not isinstance(spelling, str)
            ):
                raise ValueError("Invalid external link restoration record")
            cursor = end
        return apply_edits(target, edits)

    return restore
