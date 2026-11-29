"""Encode and restore only the covered regions of a normalized image."""

from io import BytesIO
from struct import Struct

from PIL import Image

from .parsing import _PIXEL_LIMIT

_POINT = Struct(">II")
_PATCH_LIMIT = 128 * 1024 * 1024
_INVALID_PATCH = "Invalid pixel patch in image keyset"


def _png(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _capture_patch(source: Image.Image, coverage: Image.Image) -> bytes:
    bounds = coverage.getbbox()
    if bounds is None:
        return b""
    left, top, right, bottom = bounds
    with (
        source.crop(bounds) as colors,
        coverage.crop(bounds) as alpha,
        Image.new("RGBA", (right - left, bottom - top)) as patch,
    ):
        # RGB at transparent positions stays zero, even inside the bounding box.
        patch.paste(colors, mask=alpha)
        encoded = _POINT.pack(left, top) + _png(patch)
    if len(encoded) > _PATCH_LIMIT:
        raise ValueError("Image pixel patch exceeds the storage limit")
    return encoded


def _restore_patch(data: bytes, encoded: bytes) -> bytes:
    if not encoded:
        return data
    if len(encoded) <= _POINT.size:
        raise ValueError(_INVALID_PATCH)
    left, top = _POINT.unpack_from(encoded)
    try:
        with (
            Image.open(BytesIO(data), formats=("PNG",)) as image,
            Image.open(BytesIO(encoded[_POINT.size :]), formats=("PNG",)) as patch,
        ):
            if (
                image.mode != "RGB"
                or patch.mode != "RGBA"
                or image.width * image.height > _PIXEL_LIMIT
                or image.n_frames != 1
                or patch.n_frames != 1
                or left + patch.width > image.width
                or top + patch.height > image.height
            ):
                raise ValueError(_INVALID_PATCH)
            image.paste(patch, (left, top), patch.getchannel("A"))
            image.info.clear()
            return _png(image)
    except (OSError, Image.DecompressionBombError):
        raise ValueError(_INVALID_PATCH) from None
