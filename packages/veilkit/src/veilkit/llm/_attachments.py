"""Recognize request attachments and mask the ones that can be checked locally."""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable, Iterable
from hashlib import sha256
from typing import Any

from .._detection import Match
from .._policy import Policy
from ..ocr import Recognizer, Word
from ._conversation import ConversationVeil

LABELS = {
    "image": "image",
    "image_url": "image",
    "input_image": "image",
    "document": "document",
    "file": "file",
    "input_file": "file",
    "input_audio": "audio",
}
_IMAGES = frozenset({"image/png", "image/jpeg", "image/webp"})
_PDF = "application/pdf"
_PDF_BLOCKS = frozenset({"document", "file", "input_file"})
_DATA_URL = re.compile(r"data:([a-z]+/[a-z0-9.+-]+);base64,([A-Za-z0-9+/=]*)")
_WORD_ENTRIES = 256
_OUTPUT_ENTRIES = 64
_OUTPUT_BYTES = 64 * 1024 * 1024
# The room's own ranges decide what to cover; built-ins would ignore its policy.
_ROOM_ONLY = Policy(builtins=False)


def _decoded(text: Any) -> bytes | None:
    if not isinstance(text, str):
        return None
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None


def _data_url(value: Any) -> tuple[str, bytes] | None:
    if not isinstance(value, str) or not (match := _DATA_URL.fullmatch(value)):
        return None
    data = _decoded(match[2])
    return None if data is None else (match[1], data)


def _optional_text(block: dict, *keys: str) -> bool:
    return all(isinstance(block.get(key), (str, type(None))) for key in keys)


def source(block: dict) -> tuple[str, bytes] | None:
    """Return the media type and bytes of an inline image or PDF block."""
    kind = block["type"]
    found = None
    if kind in ("image", "document"):
        allowed = {"type", "source", "cache_control"}
        if kind == "document":
            allowed |= {"title", "context", "citations"}
        media = block.get("source")
        citations = block.get("citations")
        if (
            block.keys() <= allowed
            and _optional_text(block, "title", "context")
            and (
                citations is None
                or (
                    isinstance(citations, dict)
                    and citations.keys() == {"enabled"}
                    and type(citations["enabled"]) is bool
                )
            )
            and isinstance(media, dict)
            and media.keys() == {"type", "media_type", "data"}
            and media["type"] == "base64"
            and isinstance(media["media_type"], str)
            and (data := _decoded(media["data"])) is not None
        ):
            found = media["media_type"], data
    elif kind == "image_url":
        image = block.get("image_url")
        if (
            block.keys() == {"type", "image_url"}
            and isinstance(image, dict)
            and "url" in image
            and image.keys() <= {"url", "detail"}
            and _optional_text(image, "detail")
        ):
            found = _data_url(image["url"])
    elif kind == "input_image":
        if block.keys() <= {"type", "image_url", "detail"} and _optional_text(
            block, "detail"
        ):
            found = _data_url(block.get("image_url"))
    elif kind == "file":
        file = block.get("file")
        if (
            block.keys() == {"type", "file"}
            and isinstance(file, dict)
            and "file_data" in file
            and file.keys() <= {"file_data", "filename"}
            and _optional_text(file, "filename")
        ):
            found = _data_url(file["file_data"])
    elif kind == "input_file":
        if (
            "file_data" in block
            and block.keys() <= {"type", "file_data", "filename"}
            and _optional_text(block, "filename")
        ):
            found = _data_url(block["file_data"])
    if found is None:
        return None
    if kind in _PDF_BLOCKS:
        return found if found[0] == _PDF else None
    return found if found[0] in _IMAGES else None


def rebuild(block: dict, masked: bytes, veil: Callable[[str], str]) -> dict:
    """Rebuild a block from `source` around masked media, without cache control."""
    kind = block["type"]
    media_type = _PDF if kind in _PDF_BLOCKS else "image/png"
    encoded = base64.b64encode(masked).decode("ascii")
    url = f"data:{media_type};base64,{encoded}"

    def text(value: str | None) -> str | None:
        return value if value is None else veil(value)

    if kind in ("image", "document"):
        result = {
            "type": kind,
            "source": {"type": "base64", "media_type": media_type, "data": encoded},
        }
        for key in ("title", "context"):
            if key in block:
                result[key] = text(block[key])
        if "citations" in block:
            citations = block["citations"]
            result["citations"] = citations if citations is None else dict(citations)
        return result
    if kind == "image_url":
        image = {"url": url}
        if "detail" in block["image_url"]:
            image["detail"] = text(block["image_url"]["detail"])
        return {"type": kind, "image_url": image}
    if kind == "input_image":
        result = {"type": kind, "image_url": url}
        if "detail" in block:
            result["detail"] = text(block["detail"])
        return result
    if kind == "file":
        file = {"file_data": url}
        if "filename" in block["file"]:
            file["filename"] = text(block["file"]["filename"])
        return {"type": kind, "file": file}
    result = {"type": kind, "file_data": url}
    if "filename" in block:
        result["filename"] = text(block["filename"])
    return result


class _Memo:
    """Recognize each rendered page once per conversation."""

    def __init__(self, recognizer: Recognizer, words: dict[bytes, tuple[Word, ...]]):
        self._recognizer = recognizer
        self._words = words

    def __call__(self, png: bytes, /) -> Iterable[Word]:
        key = sha256(png).digest()
        if key not in self._words:
            recognized = tuple(self._recognizer(png))
            while len(self._words) >= _WORD_ENTRIES:
                del self._words[next(iter(self._words))]
            self._words[key] = recognized
        return self._words[key]


def _image(data: bytes, recognizer: Recognizer, detector) -> bytes:
    from .. import image

    matches = image.preview_ocr(
        data, recognizer=recognizer, policy=_ROOM_ONLY, detector=detector
    )
    return image.redact(data, [match.region for match in matches])


def _pdf(data: bytes, recognizer: Recognizer, detector) -> bytes:
    from ..documents import pdf

    try:
        masked = pdf.redact(data, policy=_ROOM_ONLY, detector=detector)
    except ValueError:
        # Scanned or unmapped text pages are left to OCR on the original render.
        masked = None
    matches = pdf.preview_ocr(
        data if masked is None else masked,
        recognizer=recognizer,
        policy=_ROOM_ONLY,
        detector=detector,
    )
    if masked is not None and not matches:
        return masked
    # Rasterize even without regions so no text layer or embedded file is forwarded.
    return pdf._redact(
        data if masked is None else masked,
        [match.region for match in matches],
        None,
        None,
        empty=True,
    )


def mask(
    room: ConversationVeil, recognizer: Recognizer, media_type: str, data: bytes
) -> bytes:
    """Cover what the conversation would veil in text. Call with its lock held."""
    pdf = media_type == _PDF
    if room._media.get("recognizer") is not recognizer:
        room._media.clear()
        room._media.update(recognizer=recognizer, outputs={}, words={})
    key = (sha256(data).digest(), room._revision, pdf)
    outputs = room._media["outputs"]
    if key in outputs:
        return outputs[key]

    def detector(text: str) -> list[Match]:
        return [Match(start, end, "VEILED") for start, end in room._ranges(text)]

    memo = _Memo(recognizer, room._media["words"])
    masked = (_pdf if pdf else _image)(data, memo, detector)
    if len(masked) <= _OUTPUT_BYTES:
        while outputs and (
            len(outputs) >= _OUTPUT_ENTRIES
            or sum(map(len, outputs.values())) + len(masked) > _OUTPUT_BYTES
        ):
            del outputs[next(iter(outputs))]
        outputs[key] = masked
    return masked


def check(recognizer: Recognizer) -> None:
    """Fail early when masking dependencies or the recognizer are unavailable."""
    from PIL import Image

    from .. import image
    from ..documents import pdf  # noqa: F401
    from ..image._pixels import _png

    with Image.new("RGB", (160, 48), "white") as blank:
        image.preview_ocr(_png(blank), recognizer=recognizer)
