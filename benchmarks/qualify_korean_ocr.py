"""Measure local OCR latency and pixel coverage on a small synthetic Korean set."""

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import perf_counter_ns
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont
from veilkit import image

from .run import VerificationError, _dump_report, _environment, nearest_rank

_COVERAGE_PADDING = 2
_INK_THRESHOLD = 128
_SIZE = (760, 210)
_PHONE = "010-0000-2345"
_EMAIL = "sample@example.test"
_ACCOUNT = "12-34-56"
_Line = tuple[tuple[str, bool], ...]


@dataclass(frozen=True, slots=True)
class _Case:
    identifier: str
    font_size_px: int
    lines: tuple[_Line, ...]
    encoding: str = "PNG"
    angle: int = 0


_CASES = (
    _Case("phone-plain", 42, ((("연락처 ", False), (_PHONE, True)),)),
    _Case(
        "email-small",
        24,
        ((("접수 완료", False),), (("전자우편 ", False), (_EMAIL, True))),
    ),
    _Case(
        "phone-jpeg",
        34,
        ((("연락처 ", False), (_PHONE, True)), (("공개 접수 번호 301", False),)),
        encoding="JPEG",
    ),
    _Case(
        "phone-tilted",
        42,
        ((("연락처 ", False), (_PHONE, True)),),
        angle=7,
    ),
    _Case("account-context", 38, ((("계좌 ", False), (_ACCOUNT, True)),)),
    _Case(
        "negative-notes",
        36,
        ((("회의실 301", False),), (("공개 안내 자료", False),)),
    ),
)


@dataclass(frozen=True, slots=True)
class _Fixture:
    data: bytes
    target: Image.Image
    control: Image.Image


def _encode(source: Image.Image, encoding: str) -> bytes:
    output = BytesIO()
    options = {"quality": 65} if encoding == "JPEG" else {}
    source.save(output, format=encoding, **options)
    return output.getvalue()


def _glyph_raster(
    font: ImageFont.FreeTypeFont, character: str
) -> tuple[tuple[int, int], bytes]:
    mask = font.getmask(character, mode="L")
    return mask.size, bytes(mask)


def _verify_glyphs(font: ImageFont.FreeTypeFont, case: _Case) -> None:
    # Probe the font's missing-glyph raster with noncharacters.
    missing = {_glyph_raster(font, character) for character in ("\uffff", "\U0010ffff")}
    required = {
        character
        for line in case.lines
        for text, _ in line
        for character in text
        if not character.isspace()
    }
    for character in required:
        raster = _glyph_raster(font, character)
        if raster in missing or not any(raster[1]):
            raise ValueError("The supplied font is missing a required glyph.")


def _fixture(case: _Case, font_data: bytes) -> _Fixture:
    font = ImageFont.truetype(BytesIO(font_data), case.font_size_px)
    _verify_glyphs(font, case)
    source = Image.new("RGB", _SIZE, "white")
    target, control = Image.new("L", _SIZE), Image.new("L", _SIZE)
    source_draw = ImageDraw.Draw(source)
    masks = {True: ImageDraw.Draw(target), False: ImageDraw.Draw(control)}

    for line_index, line in enumerate(case.lines):
        x, y = 32, 42 + line_index * 70
        for text, sensitive in line:
            left, top, right, bottom = source_draw.textbbox((x, y), text, font=font)
            if not (0 <= left <= right <= _SIZE[0] and 0 <= top <= bottom <= _SIZE[1]):
                raise ValueError("The supplied font does not fit a synthetic fixture.")
            source_draw.text((x, y), text, font=font, fill="black")
            masks[sensitive].text((x, y), text, font=font, fill=255)
            x += round(font.getlength(text))

    if case.angle:
        source = source.rotate(case.angle, Image.Resampling.BICUBIC, fillcolor="white")
        target = target.rotate(case.angle, Image.Resampling.BICUBIC)
        control = control.rotate(case.angle, Image.Resampling.BICUBIC)

    lut = [255 if value >= _INK_THRESHOLD else 0 for value in range(256)]
    target, control = target.point(lut), control.point(lut)
    if ImageChops.multiply(target, control).getbbox() is not None:
        raise ValueError("Target and control ink overlap in a synthetic fixture.")
    has_target = any(sensitive for line in case.lines for _, sensitive in line)
    if bool(_area(target)) != has_target or not _area(control):
        raise ValueError("The supplied font did not render intended fixture ink.")
    return _Fixture(_encode(source, case.encoding), target, control)


def _area(mask: Image.Image) -> int:
    return mask.histogram()[255]


def _cover_mask(size: tuple[int, int], regions: Sequence[image.Region]) -> Image.Image:
    width, height = size
    coverage = Image.new("L", size)
    for region in regions:
        coverage.paste(
            255,
            (
                max(0, region.left - _COVERAGE_PADDING),
                max(0, region.top - _COVERAGE_PADDING),
                min(width, region.right + _COVERAGE_PADDING),
                min(height, region.bottom + _COVERAGE_PADDING),
            ),
        )
    return coverage


def _score(
    fixture: _Fixture, regions: Sequence[image.Region], *, output: bytes | None = None
) -> dict[str, int]:
    coverage = _cover_mask(fixture.target.size, regions)
    target_covered = _area(ImageChops.multiply(fixture.target, coverage))
    control_covered = _area(ImageChops.multiply(fixture.control, coverage))

    # Naturally black glyphs alone do not prove redaction.
    with Image.open(BytesIO(fixture.data)) as source:
        expected = source.convert("RGB")
    expected.paste((0, 0, 0), (0, 0, *expected.size), coverage)
    if output is None:
        output = image.redact(fixture.data, regions, padding=_COVERAGE_PADDING)
    with Image.open(BytesIO(output)) as redacted:
        if (
            redacted.format != "PNG"
            or redacted.mode != "RGB"
            or redacted.size != expected.size
            or redacted.tobytes() != expected.tobytes()
        ):
            raise VerificationError(
                "The redacted pixels differ from the expected output."
            )

    return {
        "regions": len(regions),
        "target_covered_pixels": target_covered,
        "target_missed_pixels": _area(fixture.target) - target_covered,
        "control_covered_pixels": control_covered,
    }


def _measure(
    case: _Case,
    fixture: _Fixture,
    *,
    language: str,
    samples: int,
    warmups: int,
) -> dict[str, Any]:
    record = {
        "id": case.identifier,
        "encoding": case.encoding,
        "font_size_px": case.font_size_px,
        "rotation_degrees": case.angle,
        "fixture_sha256": sha256(fixture.data).hexdigest(),
        "image_size_px": list(fixture.target.size),
        "expected_target_ink_pixels": _area(fixture.target),
        "expected_control_ink_pixels": _area(fixture.control),
    }
    times: list[int] = []
    scores: list[dict[str, int]] = []
    try:
        for index in range(warmups + samples):
            start = perf_counter_ns()
            regions = image.detect_regions(
                fixture.data, language=language, backend="tesseract"
            )
            elapsed = perf_counter_ns() - start
            score = _score(fixture, regions)
            if index >= warmups:
                times.append(elapsed)
                scores.append(score)
    except (OSError, RuntimeError, ValueError) as error:
        return {
            **record,
            "status": "failed",
            "error_type": type(error).__name__,
            "completed_samples": len(times),
        }

    return {
        **record,
        "status": "ok",
        "completed_samples": len(times),
        "samples_ns": times,
        "p50_ns": nearest_rank(times, 50),
        "p95_ns": nearest_rank(times, 95),
        "coverage_samples": scores,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--font", type=Path, required=True, help="A Korean-capable font."
    )
    parser.add_argument("--language", default="kor+eng", help="Local Tesseract models.")
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--warmups", type=int, default=2)
    parser.add_argument("--out", type=Path, help="Write JSON instead of printing it.")
    options = parser.parse_args(argv)
    if options.samples < 1 or options.warmups < 0:
        parser.error("Expected positive samples and nonnegative warmups.")
    if image._OCR_LANGUAGE.fullmatch(options.language) is None:
        parser.error("Expected an OCR language code or a '+'-separated list of codes.")
    try:
        font_data = options.font.read_bytes()
        fixtures = [_fixture(case, font_data) for case in _CASES]
    except OSError:
        parser.error("Could not read or load the supplied font.")
    except ValueError as error:
        parser.error(str(error))

    started = datetime.now(UTC).isoformat()
    records = [
        _measure(
            case,
            fixture,
            language=options.language,
            samples=options.samples,
            warmups=options.warmups,
        )
        for case, fixture in zip(_CASES, fixtures, strict=True)
    ]
    _dump_report(
        {
            "schema_version": 1,
            "corpus": "synthetic-korean-ocr-v1",
            "started_at_utc": started,
            "finished_at_utc": datetime.now(UTC).isoformat(),
            "environment": _environment(),
            "language": options.language,
            "font_sha256": sha256(font_data).hexdigest(),
            "clock": "perf_counter_ns",
            "timed_operation": "image.detect_regions",
            "percentile": "nearest_rank",
            "samples": options.samples,
            "warmups": options.warmups,
            "coverage_padding_px": _COVERAGE_PADDING,
            "ink_threshold": _INK_THRESHOLD,
            "fixtures": records,
        },
        options.out,
    )
    return int(any(record["status"] == "failed" for record in records))


if __name__ == "__main__":
    raise SystemExit(main())
