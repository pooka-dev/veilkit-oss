"""Reversible masking of user values in external Office relationship targets."""

import hashlib
import json
import re
from bisect import bisect_left
from urllib.parse import quote, unquote

from .._detection import _TOKEN
from .._edits import apply_edits
from .._tokens import _stored_value_prefix

_EXTERNAL = re.compile(r"^(?:mailto:|https?://[^/?#]+)", re.IGNORECASE)
_ESCAPES = re.compile(r"(?:%[0-9a-fA-F]{2})+")
_IDN = re.compile(r"(?<![a-z0-9-])xn--[a-z0-9-]*", re.ASCII | re.IGNORECASE)
_MAX_ESCAPE_LAYERS = 4


def _decode_percent(text, positions):
    parts = []
    mapped = [positions[0]]
    cursor = 0
    for match in _ESCAPES.finditer(text):
        parts.append(text[cursor : match.start()])
        mapped.extend(positions[cursor + 1 : match.start() + 1])
        run = unquote(match[0], errors="surrogateescape")
        parts.append(run)
        cursor = match.start()
        for char in run:
            cursor += 3 * len(char.encode("utf-8", errors="surrogateescape"))
            mapped.append(positions[cursor])
    parts.append(text[cursor:])
    mapped.extend(positions[cursor + 1 :])
    return "".join(parts), mapped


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


def _query_bounds(text):
    start = text.find("?")
    fragment = text.find("#")
    end = len(text) if fragment < 0 else fragment
    return (start, end) if 0 <= start < end else None


def _plain_slices(text, decoded, positions, mapped):
    # Scan raw URI spellings outside tokens which are visible after decoding.
    cursor = 0
    for match in _TOKEN.finditer(decoded):
        stop = bisect_left(positions, mapped[match.start()], lo=cursor)
        if cursor < stop:
            yield cursor, stop
        cursor = bisect_left(positions, mapped[match.end()], lo=stop)
    if cursor < len(text):
        yield cursor, len(text)


def _views(target):
    """Yield candidate URI interpretations with boundaries in the exact target."""
    text = target
    positions = range(len(text) + 1)
    raw_query = _query_bounds(target)
    for layer in range(_MAX_ESCAPE_LAYERS + 1):
        spellings = [text]
        if "+" in text:
            query = _query_bounds(text)
            if raw_query:
                # An escaped '#' or '?' in the original query is query data.
                query = tuple(bisect_left(positions, edge) for edge in raw_query)
            if query:
                start, stop = query
                if "+" in text[start:stop]:
                    spellings.append(
                        text[:start] + text[start:stop].replace("+", " ") + text[stop:]
                    )
        if not _ESCAPES.search(text):
            for spelling in spellings:
                yield from _display_views(spelling, positions)
            break
        if layer == _MAX_ESCAPE_LAYERS:
            raise ValueError("External link exceeds the supported percent-encoding depth")
        decoded, mapped = _decode_percent(text, positions)
        for start, end in _plain_slices(text, decoded, positions, mapped):
            for spelling in spellings:
                yield from _display_views(spelling[start:end], positions[start : end + 1])
        text, positions = decoded, mapped


def _prefix(keyset_id):
    return _stored_value_prefix(keyset_id) + "office-link-v1:"


def _digest(target):
    return hashlib.sha256(target.encode("utf-8")).hexdigest()


def mask_target(target, member, identifier, repeats, issue, veiler):
    """Leave delimiters and unrelated percent escapes in their original spelling."""
    prefix = _EXTERNAL.match(target)
    hits = {}
    partial_escape_edges = set()
    for view, boundaries in _views(target):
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
                try:
                    value = unquote(target[start:right], errors="strict")
                except UnicodeDecodeError:
                    raise ValueError(
                        "Cannot decode overlapping values in an external link target"
                    ) from None
                merged[-1] = (start, right, value)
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
    if veiler.token_mode == "key":
        # Store only replaced spellings. The hash binds these offsets to the
        # exact candidate target; unrelated URL query parameters stay out of the vault.
        record = json.dumps([member, identifier, _digest(masked), spelling], ensure_ascii=False)
        veiler.ordinal(_prefix(veiler.keyset_id) + record)
    return masked


def check_target(target, check_plain):
    for view, _ in _views(target):
        check_plain(view, False)


def restorer(keyset_id, originals):
    prefix = _prefix(keyset_id)
    records = {}
    for value in originals.values():
        if value.startswith(prefix):
            member, identifier, digest, edits = json.loads(value[len(prefix) :])
            records[member, identifier, digest] = edits
    if not records:
        return None

    def restore(target, member, identifier):
        edits = records.get((member, identifier, _digest(target)))
        if edits is None:
            return target
        cursor = 0
        for start, end, spelling in edits:
            token = unquote(target[start:end])
            match = _TOKEN.fullmatch(token)
            if (
                not cursor <= start < end <= len(target)
                or match is None
                or not token.startswith(f"[[veilkit:{keyset_id}:")
                or not isinstance(spelling, str)
            ):
                raise ValueError("Invalid external link restoration record")
            cursor = end
        return apply_edits(target, edits)

    return restore
