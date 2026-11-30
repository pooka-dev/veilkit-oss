"""Reversible masking of user values in external Office relationship targets."""

import hashlib
import json
import re
from urllib.parse import quote, unquote

from .._detection import _TOKEN
from .._edits import apply_edits
from .._tokens import _stored_value_prefix

_EXTERNAL = re.compile(r"^(?:mailto:|https?://[^/?#]+)", re.IGNORECASE)
_ESCAPES = re.compile(r"(?:%[0-9a-fA-F]{2})+")


def _views(target):
    """Yield decoded text and the corresponding original URI boundaries."""
    if "%" not in target:
        decoded = target
        boundaries = range(len(target) + 1)
    else:
        parts = []
        boundaries = [0]
        cursor = 0
        for match in _ESCAPES.finditer(target):
            parts.append(target[cursor : match.start()])
            boundaries.extend(range(cursor + 1, match.start() + 1))
            decoded_run = unquote(match[0], errors="surrogateescape")
            parts.append(decoded_run)
            cursor = match.start()
            for char in decoded_run:
                cursor += 3 * len(char.encode("utf-8", errors="surrogateescape"))
                boundaries.append(cursor)
        parts.append(target[cursor:])
        boundaries.extend(range(cursor + 1, len(target) + 1))
        decoded = "".join(parts)
    yield decoded, boundaries
    # HTML form queries use a literal + for space. Percent-encoded pluses
    # and plus signs in mailboxes and URL paths retain their literal meaning.
    query = target.find("?")
    fragment = target.find("#")
    limit = len(target) if fragment < 0 else fragment
    if 0 <= query < limit and "+" in target[query:limit]:
        chars = list(decoded)
        for i, raw in enumerate(boundaries[:-1]):
            if query < raw < limit and target[raw] == "+":
                chars[i] = " "
        yield "".join(chars), boundaries
    if "%" in target:
        # A literal percent escape can itself be part of a known mailbox.
        # An issued token's URI serialization is syntax in this raw view.
        cursor = 0
        for match in _TOKEN.finditer(decoded):
            stop = boundaries[match.start()]
            if cursor < stop:
                yield target[cursor:stop], range(cursor, stop + 1)
            cursor = boundaries[match.end()]
        if cursor < len(target):
            yield target[cursor:], range(cursor, len(target) + 1)


def _prefix(keyset_id):
    return _stored_value_prefix(keyset_id) + "office-link-v1:"


def _digest(target):
    return hashlib.sha256(target.encode("utf-8")).hexdigest()


def mask_target(target, member, identifier, repeats, issue, veiler):
    """Leave delimiters and unrelated percent escapes in their original spelling."""
    prefix = _EXTERNAL.match(target)
    hits = {}
    for view, boundaries in _views(target):
        for start, end in repeats(view):
            left, right = boundaries[start], boundaries[end]
            if prefix is None:
                raise ValueError("Unsupported external link scheme or missing HTTP(S) authority")
            if left < prefix.end():
                raise ValueError(
                    "Cannot mask a known original in the external link scheme or authority"
                )
            hits.setdefault((left, right), view[start:end])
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
        if any(
            edge >= width
            and re.fullmatch(r"%[0-9a-fA-F]{2}", target[edge - width : edge - width + 3])
            for edge in (left, right)
            for width in (1, 2)
        ):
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
