"""Cover explicit image regions with redaction or visual-privacy styles."""

from base64 import b64encode
from collections.abc import Iterable
from hashlib import sha256
from io import BytesIO
from typing import Literal
from uuid import uuid4
from warnings import warn

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .._keyset_store import (
    KeysetEntry,
    KeysetRecord,
    KeysetWriter,
    _require_file_snapshot,
    _save_typed_record,
)
from .._tokens import _artifact_keyset_digest
from ..masking import VeiledFile
from ._pixels import _capture_patch, _png
from .parsing import (
    _FILE_LIMIT,
    _PIXEL_LIMIT,
    Region,
    _reference_orientation,
    _require_inside,
    parse,
)

__all__ = ["ImageStyle", "redact", "veil"]

ImageStyle = Literal["box", "labeled_box", "blur", "mosaic"]
_MIN_BLUR_RADIUS = 12
_MIN_MOSAIC_BLOCK = 12


def _validate_mask_options(
    regions: Iterable[Region],
    padding: int,
    style: ImageStyle,
    label: str | None,
    blur_radius: int,
    block_size: int,
) -> tuple[Region, ...]:
    if type(padding) is not int or padding < 0:
        raise ValueError("Padding must be a nonnegative integer")
    if regions is None:
        raise ValueError("Explicit regions are required")
    if style not in ("box", "labeled_box", "blur", "mosaic"):
        raise ValueError("style must be 'box', 'labeled_box', 'blur', or 'mosaic'")
    if label is not None:
        if type(label) is not str or not label.strip():
            raise ValueError("label must be a nonempty string or None")
        if style != "labeled_box":
            raise ValueError("label requires style='labeled_box'")
    if type(blur_radius) is not int or blur_radius < _MIN_BLUR_RADIUS:
        raise ValueError(
            f"blur_radius must be an integer >= {_MIN_BLUR_RADIUS} for visual privacy"
        )
    if type(block_size) is not int or block_size < _MIN_MOSAIC_BLOCK:
        raise ValueError(
            f"block_size must be an integer >= {_MIN_MOSAIC_BLOCK} for visual privacy"
        )
    return tuple(regions)


def _warn_visual_privacy(style: ImageStyle, boxes: list[tuple[int, int, int, int]]) -> None:
    if style in ("blur", "mosaic") and boxes:
        warn(
            f"Image style={style!r} provides non-cryptographic visual privacy, not "
            "cryptographic redaction; use style='box' or 'labeled_box' for "
            "redaction-grade masking.",
            UserWarning,
            stacklevel=4,
        )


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


def _apply_style(
    image: Image.Image,
    boxes: list[tuple[int, int, int, int]],
    *,
    style: ImageStyle,
    label: str | None,
    blur_radius: int,
    block_size: int,
) -> None:
    if style == "box":
        draw = ImageDraw.Draw(image)
        for box in boxes:
            draw.rectangle(box, fill="black")
        return
    if style == "labeled_box":
        text = label or "REDACTED"
        try:
            font = ImageFont.load_default(size=12)
        except TypeError:
            font = ImageFont.load_default()
        for left, top, right, bottom in boxes:
            w = right - left + 1
            h = bottom - top + 1
            # Render onto a clipped tile so label glyphs never escape the region bounds.
            with Image.new("RGB", (w, h), "black") as tile:
                if w >= 12 and h >= 10:
                    tdraw = ImageDraw.Draw(tile)
                    try:
                        bbox = tdraw.textbbox((0, 0), text, font=font)
                        tw = bbox[2] - bbox[0]
                        th = bbox[3] - bbox[1]
                        tx = max(1, (w - tw) // 2 - bbox[0])
                        ty = max(0, (h - th) // 2 - bbox[1])
                        tdraw.text((tx, ty), text, fill="white", font=font)
                    except UnicodeEncodeError:
                        fallback = "REDACTED"
                        bbox = tdraw.textbbox((0, 0), fallback, font=font)
                        tw = bbox[2] - bbox[0]
                        th = bbox[3] - bbox[1]
                        tx = max(1, (w - tw) // 2 - bbox[0])
                        ty = max(0, (h - th) // 2 - bbox[1])
                        tdraw.text((tx, ty), fallback, fill="white", font=font)
                image.paste(tile, (left, top))
        return
    if style == "blur":
        _warn_visual_privacy(style, boxes)
        # Sample from the untouched source image so overlapping blur boxes stay clean.
        source = image.copy()
        try:
            for left, top, right, bottom in boxes:
                crop_box = (left, top, right + 1, bottom + 1)
                with source.crop(crop_box) as patch:
                    blurred = patch.filter(ImageFilter.GaussianBlur(radius=blur_radius))
                    try:
                        image.paste(blurred, (left, top))
                    finally:
                        blurred.close()
        finally:
            source.close()
        return
    # style == "mosaic"
    _warn_visual_privacy(style, boxes)
    source = image.copy()
    try:
        for left, top, right, bottom in boxes:
            crop_box = (left, top, right + 1, bottom + 1)
            w = right - left + 1
            h = bottom - top + 1
            small_w = max(1, w // block_size)
            small_h = max(1, h // block_size)
            with source.crop(crop_box) as patch:
                small = patch.resize((small_w, small_h), Image.Resampling.BILINEAR)
                try:
                    pixelated = small.resize((w, h), Image.Resampling.NEAREST)
                    try:
                        image.paste(pixelated, (left, top))
                    finally:
                        pixelated.close()
                finally:
                    small.close()
    finally:
        source.close()


def _open_normalized(data: bytes, pixel_engine: Literal["pillow", "rust"]) -> Image.Image:
    if pixel_engine == "rust":
        from .. import _native_formats

        if len(data) > _FILE_LIMIT:
            raise ValueError("Image exceeds the 16 MiB input limit")
        normalized = _native_formats.load().mask_png(
            data, [], 0, _reference_orientation
        )
        return Image.open(BytesIO(normalized), formats=("PNG",))
    if pixel_engine == "pillow":
        return parse(data)
    raise ValueError("Pixel engine must be pillow or rust")


def redact(
    data: bytes,
    regions: Iterable[Region],
    *,
    padding: int = 2,
    pixel_engine: Literal["pillow", "rust"] = "pillow",
    style: ImageStyle = "box",
    label: str | None = None,
    blur_radius: int = 16,
    block_size: int = 16,
) -> bytes:
    """Cover explicit regions and return a fresh PNG."""
    if pixel_engine not in ("pillow", "rust"):
        raise ValueError("Pixel engine must be pillow or rust")
    region_list = _validate_mask_options(
        regions, padding, style, label, blur_radius, block_size
    )
    if pixel_engine == "rust" and style == "box":
        from .. import _native_formats

        if len(data) > _FILE_LIMIT:
            raise ValueError("Image exceeds the 16 MiB input limit")
        boxes = []
        for region in region_list:
            if region.right > _PIXEL_LIMIT or region.bottom > _PIXEL_LIMIT:
                raise ValueError(
                    "Region extends outside the orientation-corrected image"
                )
            boxes.append((region.left, region.top, region.right, region.bottom))
        return _native_formats.load().mask_png(
            data, boxes, min(padding, _PIXEL_LIMIT), _reference_orientation
        )
    with _open_normalized(data, pixel_engine) as image:
        boxes = [_padded_box(image, region, padding) for region in region_list]
        _apply_style(
            image,
            boxes,
            style=style,
            label=label,
            blur_radius=blur_radius,
            block_size=block_size,
        )
        return _png(image)


def _veil_pixels(
    data: bytes,
    regions: tuple[Region, ...],
    padding: int,
    pixel_engine: Literal["pillow", "rust"],
    *,
    style: ImageStyle,
    label: str | None,
    blur_radius: int,
    block_size: int,
) -> tuple[bytes, bytes]:
    with _open_normalized(data, pixel_engine) as image, Image.new(
        "1", image.size
    ) as coverage:
        draw = ImageDraw.Draw(coverage)
        boxes = [_padded_box(image, region, padding) for region in regions]
        for box in boxes:
            draw.rectangle(box, fill=1)
        patch = _capture_patch(image, coverage)
        _apply_style(
            image,
            boxes,
            style=style,
            label=label,
            blur_radius=blur_radius,
            block_size=block_size,
        )
        return _png(image), patch


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    regions: Iterable[Region],
    padding: int = 2,
    pixel_engine: Literal["pillow", "rust"] = "pillow",
    restore_mode: Literal["original", "pixels"] = "original",
    style: ImageStyle = "box",
    label: str | None = None,
    blur_radius: int = 16,
    block_size: int = 16,
) -> VeiledFile:
    """Cover regions and save either the source file or the covered pixels."""
    if restore_mode not in ("original", "pixels"):
        raise ValueError("restore_mode must be 'original' or 'pixels'")
    if pixel_engine not in ("pillow", "rust"):
        raise ValueError("Pixel engine must be pillow or rust")
    if restore_mode == "original":
        _require_file_snapshot(store)
    if not isinstance(data, bytes):
        raise TypeError("Image data must be bytes")
    buffer = memoryview(data)
    if buffer.nbytes > _FILE_LIMIT:
        raise ValueError("Image exceeds the 16 MiB input limit")
    if type(data) is not bytes:
        data = buffer.tobytes()
    region_list = _validate_mask_options(
        regions, padding, style, label, blur_radius, block_size
    )
    if restore_mode == "pixels":
        masked, patch = _veil_pixels(
            data,
            region_list,
            padding,
            pixel_engine,
            style=style,
            label=label,
            blur_radius=blur_radius,
            block_size=block_size,
        )
    else:
        # Avoid emitting duplicate warning by invoking inner rendering directly.
        if pixel_engine == "rust" and style == "box":
            from .. import _native_formats

            boxes = []
            for region in region_list:
                if region.right > _PIXEL_LIMIT or region.bottom > _PIXEL_LIMIT:
                    raise ValueError(
                        "Region extends outside the orientation-corrected image"
                    )
                boxes.append((region.left, region.top, region.right, region.bottom))
            masked = _native_formats.load().mask_png(
                data, boxes, min(padding, _PIXEL_LIMIT), _reference_orientation
            )
        elif pixel_engine in ("pillow", "rust"):
            with _open_normalized(data, pixel_engine) as image:
                boxes = [_padded_box(image, region, padding) for region in region_list]
                _apply_style(
                    image,
                    boxes,
                    style=style,
                    label=label,
                    blur_radius=blur_radius,
                    block_size=block_size,
                )
                masked = _png(image)
        else:
            raise ValueError("Pixel engine must be pillow or rust")
    keyset_id = uuid4().hex
    digest = _artifact_keyset_digest(keyset_id, masked, kind="image")
    storage_id = digest[:32]
    if restore_mode == "pixels":
        payload = digest + sha256(patch).hexdigest() + b64encode(patch).decode("ascii")
        entry = KeysetEntry(ordinal=1, original=payload, data_type="image_pixels")
    else:
        payload = digest + b64encode(data).decode("ascii")
        entry = KeysetEntry(ordinal=1, original=payload, data_type="image_original")
    _save_typed_record(store, KeysetRecord(keyset_id=storage_id, entries=(entry,)))
    return VeiledFile(masked, keyset_id)
