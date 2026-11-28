"""Detect local OCR regions and permanently redact image pixels."""

import re
from collections import defaultdict
from collections.abc import Iterable
from csv import QUOTE_NONE, DictReader
from dataclasses import dataclass
from io import BytesIO, StringIO
from os import PathLike
from subprocess import CalledProcessError, TimeoutExpired, run
from threading import TIMEOUT_MAX
from typing import Literal
from warnings import catch_warnings, simplefilter

from PIL import ExifTags, Image, ImageDraw, ImageOps

from ._detection import detect_pii

_FORMATS = ("PNG", "JPEG", "WEBP")
_FILE_LIMIT = 16 * 1024 * 1024
_PIXEL_LIMIT = 20_000_000
_OCR_LANGUAGE = re.compile(r"[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*")
_OCR_FAILURE = (
    "Local OCR failed. Check Tesseract, the requested language data, and the timeout."
)
OCRBackend = Literal["auto", "vision", "vision-word", "rapidocr", "tesseract"]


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


def _ocr_lines(
    image: Image.Image, language: str, timeout: float
) -> Iterable[list[tuple[str, Region]]]:
    png = BytesIO()
    image.save(png, format="PNG")
    try:
        output = run(
            [
                "tesseract",
                "stdin",
                "stdout",
                "-l",
                language,
                "-c",
                "tessedit_create_tsv=1",
            ],
            input=png.getvalue(),
            capture_output=True,
            timeout=timeout,
            check=True,
        )
        tsv = output.stdout.decode("utf-8")
    except (OSError, CalledProcessError, TimeoutExpired, UnicodeDecodeError):
        raise RuntimeError(_OCR_FAILURE) from None
    # Tesseract can succeed even when a requested model fails to load.
    if b"Failed loading language" in output.stderr:
        raise RuntimeError(_OCR_FAILURE)

    lines: dict[tuple[int, ...], list[tuple[str, Region]]] = defaultdict(list)
    axes = ("page_num", "block_num", "par_num", "line_num")
    coordinates = ("left", "top", "width", "height")
    rows = DictReader(StringIO(tsv), delimiter="\t", quoting=QUOTE_NONE)
    if not {*axes, *coordinates, "text", "level"} <= set(rows.fieldnames or ()):
        raise RuntimeError("Local OCR returned invalid TSV")
    for row in rows:
        word = (row["text"] or "").strip()
        if row["level"] != "5" or not word:
            continue
        left, top, width, height = (int(row[key]) for key in coordinates)
        if width <= 0 or height <= 0:
            continue
        box = Region(left, top, left + width, top + height)
        _require_inside(box, image)
        line = tuple(int(row[key]) for key in axes)
        lines[line].append((word, box))
    return lines.values()


def _detect(
    image: Image.Image,
    language: str,
    timeout: float,
    backend: OCRBackend,
    model_dir: str | PathLike[str] | None,
) -> list[Region]:
    from . import _image_ocr

    if not isinstance(language, str) or _OCR_LANGUAGE.fullmatch(language) is None:
        raise ValueError("OCR language must be a code or a '+'-separated list of codes")
    if type(timeout) not in (int, float) or not 0 < timeout <= TIMEOUT_MAX:
        raise ValueError("OCR timeout must be positive and within the supported range")
    selected = _image_ocr.select(backend)
    if selected != "tesseract":
        return _image_ocr.detect(image, selected, language, timeout, model_dir)

    regions: list[Region] = []
    for line in _ocr_lines(image, language, timeout):
        spans: list[tuple[int, int, Region]] = []
        offset = 0
        for word, box in line:
            end = offset + len(word)
            spans.append((offset, end, box))
            offset = end + 1

        for match in detect_pii(" ".join(word for word, _ in line)):
            boxes = [
                box
                for start, end, box in spans
                if start < match.end and end > match.start
            ]
            if boxes:
                regions.append(
                    Region(
                        min(box.left for box in boxes),
                        min(box.top for box in boxes),
                        max(box.right for box in boxes),
                        max(box.bottom for box in boxes),
                    )
                )
    return regions


def detect_regions(
    data: bytes,
    *,
    language: str = "kor+eng",
    timeout: float = 10,
    backend: OCRBackend = "auto",
    model_dir: str | PathLike[str] | None = None,
) -> list[Region]:
    """Return image regions for structured PII detected in local OCR text."""
    return _detect(_decode(data), language, timeout, backend, model_dir)


def redact(
    data: bytes,
    regions: Iterable[Region] | None = None,
    *,
    padding: int = 2,
    language: str = "kor+eng",
    timeout: float = 10,
    backend: OCRBackend = "auto",
    model_dir: str | PathLike[str] | None = None,
    pixel_engine: Literal["pillow", "rust"] = "pillow",
) -> bytes:
    """Paint explicit or OCR-detected regions black and return a fresh PNG."""
    if type(padding) is not int or padding < 0:
        raise ValueError("Padding must be a nonnegative integer")
    if pixel_engine == "rust":
        from . import _native_formats

        if regions is None:
            raise ValueError("The Rust PNG engine requires explicit regions")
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
    if regions is None:
        regions = _detect(image, language, timeout, backend, model_dir)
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
