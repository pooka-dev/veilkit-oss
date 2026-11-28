"""Permanently redact explicit image regions."""

from collections.abc import Iterable
from dataclasses import dataclass
from io import BytesIO
from struct import error as StructError
from struct import unpack_from
from typing import Literal
from warnings import catch_warnings, simplefilter

from PIL import ExifTags, Image, ImageDraw, ImageOps

_FORMATS = ("PNG", "JPEG", "WEBP")
_FILE_LIMIT = 16 * 1024 * 1024
_PIXEL_LIMIT = 20_000_000


@dataclass(frozen=True, slots=True)
class Region:
    """Half-open pixel bounds in the orientation-corrected image."""

    left: int
    top: int
    right: int
    bottom: int

    def __post_init__(self) -> None:
        if (
            any(
                type(value) is not int
                for value in (self.left, self.top, self.right, self.bottom)
            )
            or not 0 <= self.left < self.right
            or not 0 <= self.top < self.bottom
        ):
            raise ValueError("Region must have nonnegative, positive-area pixel bounds")


def _decode(data: bytes) -> Image.Image:
    if len(data) > _FILE_LIMIT:
        raise ValueError("Image exceeds the 16 MiB input limit")
    try:
        with Image.open(BytesIO(data), formats=_FORMATS) as source:
            if source.width * source.height > _PIXEL_LIMIT:
                raise ValueError("Image exceeds the 20 megapixel limit")
            if getattr(source, "n_frames", 1) != 1:
                raise ValueError("Animated images are unsupported")
            rgba = ImageOps.exif_transpose(source).convert("RGBA")
    except (OSError, Image.DecompressionBombError):
        raise ValueError("Invalid or unsupported image") from None

    clean = Image.new("RGB", rgba.size, "white")
    clean.paste(rgba, mask=rgba.getchannel("A"))
    return clean


def _reference_orientation(data: bytes) -> int:
    """Read the same EXIF orientation used to assign public pixel coordinates."""
    tiff = data.removeprefix(b"Exif\x00\x00")
    byte_order = {b"II*\x00": "<", b"MM\x00*": ">"}.get(tiff[:4])
    if byte_order is None:
        raise ValueError("Unsupported PNG orientation metadata")
    try:
        (directory,) = unpack_from(byte_order + "I", tiff, 4)
        (entries,) = unpack_from(byte_order + "H", tiff, directory)
    except StructError:
        raise ValueError("Unsupported PNG orientation metadata") from None
    start = directory + 2
    stop = start + 12 * entries
    if directory < 8 or stop + 4 > len(tiff):
        raise ValueError("Unsupported PNG orientation metadata")
    tags = (
        unpack_from(byte_order + "H", tiff, position)[0]
        for position in range(start, stop, 12)
    )
    if sum(tag == ExifTags.Base.Orientation for tag in tags) > 1:
        raise ValueError("Unsupported PNG orientation metadata")

    with catch_warnings(record=True) as warnings:
        simplefilter("always", UserWarning)
        try:
            exif = Image.Exif()
            exif.load(data)
            orientation = exif.get(ExifTags.Base.Orientation, 1)
        except (OSError, OverflowError, TypeError, ValueError):
            raise ValueError("Unsupported PNG orientation metadata") from None
    if warnings or type(orientation) is not int or not 1 <= orientation <= 8:
        raise ValueError("Unsupported PNG orientation metadata")
    return orientation


def _require_inside(region: Region, image: Image.Image) -> None:
    if region.right > image.width or region.bottom > image.height:
        raise ValueError("Region extends outside the orientation-corrected image")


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
        from . import _native_formats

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
    image = _decode(data)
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
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
