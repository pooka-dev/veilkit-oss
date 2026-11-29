"""Decode and normalize image pixels for region coordinates."""

from dataclasses import dataclass
from io import BytesIO
from struct import error as StructError
from struct import unpack_from
from warnings import catch_warnings, simplefilter

from PIL import ExifTags, Image, ImageOps

__all__ = ["Region", "parse"]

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


def parse(data: bytes) -> Image.Image:
    """Return a detached RGB image in display orientation with alpha over white."""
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
