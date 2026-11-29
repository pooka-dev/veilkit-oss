"""Cover explicit image regions and optionally save the original file."""

from base64 import b64encode
from collections.abc import Iterable
from io import BytesIO
from typing import Literal
from uuid import uuid4

from PIL import ImageDraw

from .._keyset_store import KeysetStore
from .._tokens import _artifact_keyset_digest, _image_value_prefix
from ..masking import PseudonymizedFile
from .parsing import (
    _FILE_LIMIT,
    _PIXEL_LIMIT,
    Region,
    _reference_orientation,
    _require_inside,
    parse,
)

__all__ = ["redact", "veil"]


def redact(
    data: bytes,
    regions: Iterable[Region],
    *,
    padding: int = 2,
    pixel_engine: Literal["pillow", "rust"] = "pillow",
) -> bytes:
    """Paint explicit regions black and return a fresh PNG."""
    if type(padding) is not int or padding < 0:
        raise ValueError("Padding must be a nonnegative integer")
    if regions is None:
        raise ValueError("Explicit regions are required")
    if pixel_engine == "rust":
        from .. import _native_formats

        if len(data) > _FILE_LIMIT:
            raise ValueError("Image exceeds the 16 MiB input limit")
        boxes = []
        for region in regions:
            if region.right > _PIXEL_LIMIT or region.bottom > _PIXEL_LIMIT:
                raise ValueError(
                    "Region extends outside the orientation-corrected image"
                )
            boxes.append((region.left, region.top, region.right, region.bottom))
        return _native_formats.load().mask_png(
            data, boxes, min(padding, _PIXEL_LIMIT), _reference_orientation
        )
    if pixel_engine != "pillow":
        raise ValueError("Pixel engine must be pillow or rust")
    output = BytesIO()
    with parse(data) as image:
        draw = ImageDraw.Draw(image)
        for region in regions:
            _require_inside(region, image)
            draw.rectangle(
                (
                    max(0, region.left - padding),
                    max(0, region.top - padding),
                    min(image.width, region.right + padding) - 1,
                    min(image.height, region.bottom + padding) - 1,
                ),
                fill="black",
            )
        image.save(output, format="PNG")
    return output.getvalue()


def veil(
    data: bytes,
    store: KeysetStore,
    *,
    regions: Iterable[Region],
    padding: int = 2,
    pixel_engine: Literal["pillow", "rust"] = "pillow",
) -> PseudonymizedFile:
    """Cover regions and save the original file for exact recovery."""
    if not isinstance(data, bytes):
        raise TypeError("Image data must be bytes")
    buffer = memoryview(data)
    if buffer.nbytes > _FILE_LIMIT:
        raise ValueError("Image exceeds the 16 MiB input limit")
    if type(data) is not bytes:
        data = buffer.tobytes()
    masked = redact(data, regions, padding=padding, pixel_engine=pixel_engine)
    keyset_id = uuid4().hex
    digest = _artifact_keyset_digest(keyset_id, masked, kind="image")
    storage_id = digest[:32]
    original = b64encode(data).decode("ascii")
    record = _image_value_prefix(storage_id) + digest + original
    store._save(storage_id, (record,))
    return PseudonymizedFile(masked, keyset_id)
