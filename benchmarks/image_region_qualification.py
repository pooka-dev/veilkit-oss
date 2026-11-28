"""Verify selective image redaction and measure local region localization."""

import argparse
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import perf_counter_ns

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps
from PIL.PngImagePlugin import PngInfo
from veilkit import image

from .memory_budget import _require_envelope, _snapshot
from .run import _dump_report, _environment, nearest_rank

_SIZE = (960, 420)
_FIELD = (280, 150, 835, 238)
_ROI_SCALE = 3
_ROI_BORDER = 12
_PADDING = 4
_METHODS = (
    "explicit",
    "trusted-template",
    "whole-ocr",
    "roi-ocr-3x",
    "ocr-roi-fallback",
)
_EMAIL = "contact@example.invalid"
_PHONE = "010-0000-2345"


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    value: str = _EMAIL
    size: int = 31
    at: tuple[int, int] = (320, 176)
    scale: int = 1
    angle: int = 0
    encoding: str = "PNG"
    exif: int | None = None
    layout_verified: bool = True


_CASES = (
    Case("standard"),
    Case("double-resolution", scale=2),
    Case("tiny-email", size=12),
    Case("exif-jpeg", value=_PHONE, encoding="JPEG", exif=6),
    Case("webp", value=_PHONE, encoding="WEBP"),
    Case("tilted", value=_PHONE, angle=8, layout_verified=False),
    Case("moved-field", at=(320, 290), layout_verified=False),
    Case("wrapped-email", value="contact@\nexample.invalid", layout_verified=False),
    Case("signature", value="", layout_verified=False),
    Case("public-only", value="", layout_verified=False),
)


@dataclass(slots=True)
class Fixture:
    data: bytes
    pixels: Image.Image
    target: Image.Image
    control: Image.Image
    compression_delta: Image.Image | None


def _encode(picture: Image.Image, case: Case) -> bytes:
    output = BytesIO()
    options = {}
    if case.encoding == "PNG":
        metadata = PngInfo()
        metadata.add_text("Comment", "Synthetic source metadata")
        options["pnginfo"] = metadata
    if case.encoding in ("JPEG", "WEBP"):
        exif = Image.Exif()
        exif[270] = "Synthetic source metadata"
        if case.exif == 6:
            picture = picture.transpose(Image.Transpose.ROTATE_90)
            exif[274] = case.exif
        options.update(exif=exif, quality=88)
    picture.save(output, format=case.encoding, **options)
    return output.getvalue()


def _fixture(case: Case, font_path: Path) -> Fixture:
    picture = Image.new("RGB", _SIZE, "white")
    target, control = Image.new("L", _SIZE), Image.new("L", _SIZE)
    pixels, target_draw, control_draw = map(ImageDraw.Draw, (picture, target, control))
    title = ImageFont.truetype(font_path, 28)
    field_font = ImageFont.truetype(font_path, case.size)
    for position, value in (
        ((82, 70), "Public service record"),
        ((95, 176), "Contact"),
        ((83, 353), "Receipt 73 / public footer"),
    ):
        pixels.text(position, value, font=title, fill=(45, 46, 48))
        control_draw.text(position, value, font=title, fill=255)
    control_picture = picture.copy()
    if case.value:
        pixels.multiline_text(case.at, case.value, font=field_font, fill=(19, 33, 45))
        target_draw.multiline_text(case.at, case.value, font=field_font, fill=255)
    if case.name == "signature":
        points = [
            (342, 205),
            (378, 173),
            (387, 210),
            (418, 177),
            (479, 213),
            (525, 184),
        ]
        pixels.line(points, fill=(24, 48, 85), width=4)
        target_draw.line(points, fill=255, width=4)
    if case.angle:
        picture = picture.rotate(
            case.angle, Image.Resampling.BICUBIC, fillcolor="white"
        )
        control_picture = control_picture.rotate(
            case.angle, Image.Resampling.BICUBIC, fillcolor="white"
        )
        target = target.rotate(case.angle, Image.Resampling.BICUBIC)
        control = control.rotate(case.angle, Image.Resampling.BICUBIC)
    if case.scale != 1:
        size = tuple(value * case.scale for value in _SIZE)
        picture, control_picture, target, control = (
            layer.resize(size, Image.Resampling.NEAREST)
            for layer in (picture, control_picture, target, control)
        )
    data = _encode(picture, case)
    with Image.open(BytesIO(data)) as source:
        if not source.info:
            raise ValueError("Expected source metadata to test removal.")
        actual = ImageOps.exif_transpose(source).convert("RGB")
    lut = [0] + [255] * 255
    target, control = target.point(lut), control.point(lut)
    if actual.size != target.size or bool(target.getbbox()) != (
        case.name != "public-only"
    ):
        raise ValueError("The fixture does not match its oriented target raster.")
    if ImageChops.multiply(target, control).getbbox() is not None:
        raise ValueError("The target and public control must not overlap.")
    delta = None
    if case.encoding in ("JPEG", "WEBP"):
        with Image.open(BytesIO(_encode(control_picture, case))) as reference:
            counterpart = ImageOps.exif_transpose(reference).convert("RGB")
        red, green, blue = ImageChops.difference(actual, counterpart).split()
        delta = ImageChops.lighter(red, ImageChops.lighter(green, blue)).point(lut)
    return Fixture(data, actual, target, control, delta)


def _slot(width: int, height: int) -> image.Region:
    left, top, right, bottom = _FIELD
    base_w, base_h = _SIZE
    return image.Region(
        left * width // base_w,
        top * height // base_h,
        -(-right * width // base_w),
        -(-bottom * height // base_h),
    )


def _project(box: image.Region, slot: image.Region) -> image.Region | None:
    left = max(slot.left, slot.left + (box.left - _ROI_BORDER) // _ROI_SCALE)
    top = max(slot.top, slot.top + (box.top - _ROI_BORDER) // _ROI_SCALE)
    right = min(slot.right, slot.left - (-(box.right - _ROI_BORDER) // _ROI_SCALE))
    bottom = min(slot.bottom, slot.top - (-(box.bottom - _ROI_BORDER) // _ROI_SCALE))
    return (
        image.Region(left, top, right, bottom)
        if left < right and top < bottom
        else None
    )


def _crop_ocr(data: bytes, slot: image.Region, language: str) -> list[image.Region]:
    with Image.open(BytesIO(data)) as source:
        crop = (
            ImageOps.exif_transpose(source)
            .convert("RGB")
            .crop((slot.left, slot.top, slot.right, slot.bottom))
        )
    crop = crop.resize(
        (crop.width * _ROI_SCALE, crop.height * _ROI_SCALE), Image.Resampling.LANCZOS
    )
    bordered = ImageOps.expand(crop, border=_ROI_BORDER, fill="white")
    png = BytesIO()
    bordered.save(png, "PNG")
    return [
        mapped
        for box in image.detect_regions(
            png.getvalue(), language=language, backend="tesseract"
        )
        if (mapped := _project(box, slot)) is not None
    ]


def _select(
    case: Case, fixture: Fixture, method: str, language: str
) -> list[image.Region] | None:
    if method == "explicit":
        bounds = fixture.target.getbbox()
        return [image.Region(*bounds)] if bounds is not None else []
    if method == "whole-ocr":
        return image.detect_regions(
            fixture.data, language=language, backend="tesseract"
        )
    slot = _slot(*fixture.pixels.size)
    if method == "trusted-template":
        return [slot] if case.layout_verified else None
    if method == "ocr-roi-fallback":
        boxes = image.detect_regions(
            fixture.data, language=language, backend="tesseract"
        )
        if boxes or not case.layout_verified:
            return boxes
    return _crop_ocr(fixture.data, slot, language)


def _score(
    fixture: Fixture, boxes: list[image.Region], output: bytes
) -> dict[str, int]:
    mask = Image.new("L", fixture.pixels.size)
    width, height = fixture.pixels.size
    for box in boxes:
        mask.paste(
            255,
            (
                max(0, box.left - _PADDING),
                max(0, box.top - _PADDING),
                min(width, box.right + _PADDING),
                min(height, box.bottom + _PADDING),
            ),
        )
    expected = fixture.pixels.copy()
    expected.paste((0, 0, 0), (0, 0, width, height), mask)
    with Image.open(BytesIO(output)) as actual:
        if (
            actual.format != "PNG"
            or actual.mode != "RGB"
            or actual.info
            or actual.size != expected.size
            or actual.tobytes() != expected.tobytes()
        ):
            raise ValueError("The actual PNG fails the pixel and metadata oracle.")
    score = {
        "regions": len(boxes),
        "painted_pixels": mask.histogram()[255],
        "target_missed_pixels": ImageChops.subtract(fixture.target, mask).histogram()[
            255
        ],
        "public_ink_covered_pixels": ImageChops.multiply(
            fixture.control, mask
        ).histogram()[255],
    }
    if fixture.compression_delta is not None:
        outside = ImageChops.subtract(fixture.compression_delta, mask)
        score["decoded_differences_outside_mask"] = outside.histogram()[255]
    return score


def _measure(
    case: Case, fixture: Fixture, method: str, args: argparse.Namespace
) -> dict:
    durations, scores = [], []
    for index in range(args.warmups + args.samples):
        start = perf_counter_ns()
        boxes = _select(case, fixture, method, args.language)
        if boxes is None:
            return {
                "method": method,
                "status": "abstained",
                "reason": "layout not verified",
            }
        masked = image.redact(fixture.data, boxes, padding=_PADDING)
        elapsed = perf_counter_ns() - start
        score = _score(fixture, boxes, masked)
        if index >= args.warmups:
            durations.append(elapsed)
            scores.append(score)
    return {
        "method": method,
        "status": "checked-png",
        "samples_ns": durations,
        "p95_ns": nearest_rank(durations, 95),
        "pixel_samples": scores,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--font",
        type=Path,
        default=Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    )
    parser.add_argument("--language", default="kor+eng")
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--warmups", type=int, default=2)
    parser.add_argument("--require-envelope", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.samples < 1 or args.warmups < 0:
        parser.error("Expected positive samples and nonnegative warmups.")
    if args.require_envelope:
        _require_envelope()
    results = []
    for case in _CASES:
        fixture = _fixture(case, args.font)
        results.append(
            {
                "id": case.name,
                "size_px": list(fixture.pixels.size),
                "encoding": case.encoding,
                "angle": case.angle,
                "exif_orientation": case.exif,
                "font_size_px": case.size,
                "fixture_sha256": sha256(fixture.data).hexdigest(),
                "target_ink_pixels": fixture.target.histogram()[255],
                "public_ink_pixels": fixture.control.histogram()[255],
                "methods": [
                    _measure(case, fixture, method, args) for method in _METHODS
                ],
            }
        )
    _dump_report(
        {
            "environment": _environment(),
            "font_sha256": sha256(args.font.read_bytes()).hexdigest(),
            "language": args.language,
            "samples": args.samples,
            "warmups": args.warmups,
            "require_envelope": args.require_envelope,
            "memory": _snapshot(),
            "results": results,
        },
        args.out,
    )


if __name__ == "__main__":
    main()
