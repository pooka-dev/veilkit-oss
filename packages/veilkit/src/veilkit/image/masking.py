"""Cover explicit image regions and optionally save the original file."""

from base64 import b64encode
from collections.abc import Iterable
from hashlib import sha256
from io import BytesIO
from typing import Literal
from uuid import uuid4

from PIL import Image, ImageDraw

from .._keyset_store import KeysetWriter, _require_file_snapshot
from .._tokens import (
    _artifact_keyset_digest,
    _image_pixel_value_prefix,
    _image_value_prefix,
)
from ..masking import PseudonymizedFile
from ._pixels import _capture_patch, _png
from .parsing import (
    _FILE_LIMIT,
    _PIXEL_LIMIT,
    Region,
    _reference_orientation,
    _require_inside,
    parse,
)

__all__ = ["redact", "veil"]


def _validate_mask_options(regions: Iterable[Region], padding: int) -> None:
    if type(padding) is not int or padding < 0:
        raise ValueError("Padding must be a nonnegative integer")
    if regions is None:
        raise ValueError("Explicit regions are required")


def _padded_box(
    image: Image.Image, region: Region, padding: int
) -> tuple[int, int, int, int]:
    _require_inside(region, image)
    return (
        max(0, region.left - padding),
        max(0, region.top - padding),
        min(image.width, region.right + padding) - 1,
        min(image.height, region.bottom + padding) - 1,
    )


def redact(
    data: bytes,
    regions: Iterable[Region],
    *,
    padding: int = 2,
    pixel_engine: Literal["pillow", "rust"] = "pillow",
) -> bytes:
    """Paint explicit regions black and return a fresh PNG."""
    _validate_mask_options(regions, padding)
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
    with parse(data) as image:
        draw = ImageDraw.Draw(image)
        for region in regions:
            draw.rectangle(_padded_box(image, region, padding), fill="black")
        return _png(image)


def _veil_pixels(
    data: bytes,
    regions: Iterable[Region],
    padding: int,
    pixel_engine: Literal["pillow", "rust"],
) -> tuple[bytes, bytes]:
    _validate_mask_options(regions, padding)
    if pixel_engine == "rust":
        # Only load the RGB output of the native decoder through Pillow.
        normalized = redact(data, (), padding=0, pixel_engine="rust")
        image = Image.open(BytesIO(normalized), formats=("PNG",))
    elif pixel_engine == "pillow":
        image = parse(data)
    else:
        raise ValueError("Pixel engine must be pillow or rust")
    with image, Image.new("1", image.size) as coverage:
        draw = ImageDraw.Draw(coverage)
        for region in regions:
            draw.rectangle(_padded_box(image, region, padding), fill=1)
        patch = _capture_patch(image, coverage)
        image.paste((0, 0, 0), mask=coverage)
        return _png(image), patch


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    regions: Iterable[Region],
    padding: int = 2,
    pixel_engine: Literal["pillow", "rust"] = "pillow",
    restore_mode: Literal["original", "pixels"] = "original",
) -> PseudonymizedFile:
    """Cover regions and save either the source file or the covered pixels."""
    if restore_mode not in ("original", "pixels"):
        raise ValueError("restore_mode must be 'original' or 'pixels'")
    if restore_mode == "original":
        _require_file_snapshot(store)
    if not isinstance(data, bytes):
        raise TypeError("Image data must be bytes")
    buffer = memoryview(data)
    if buffer.nbytes > _FILE_LIMIT:
        raise ValueError("Image exceeds the 16 MiB input limit")
    if type(data) is not bytes:
        data = buffer.tobytes()
    if restore_mode == "pixels":
        masked, patch = _veil_pixels(data, regions, padding, pixel_engine)
    else:
        masked = redact(data, regions, padding=padding, pixel_engine=pixel_engine)
    keyset_id = uuid4().hex
    digest = _artifact_keyset_digest(keyset_id, masked, kind="image")
    storage_id = digest[:32]
    if restore_mode == "pixels":
        record = (
            _image_pixel_value_prefix(storage_id)
            + digest
            + sha256(patch).hexdigest()
            + b64encode(patch).decode("ascii")
        )
    else:
        record = (
            _image_value_prefix(storage_id) + digest + b64encode(data).decode("ascii")
        )
    store._save(storage_id, (record,))
    return PseudonymizedFile(masked, keyset_id)
