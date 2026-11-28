import unittest
from contextlib import redirect_stderr
from io import BytesIO, StringIO
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image, ImageFont
from veilkit.image import Region

from benchmarks import platform_ocr_replay as comparison
from benchmarks.qualify_korean_ocr import (
    _Case,
    _encode,
    _Fixture,
    _measure,
    _score,
    _verify_glyphs,
    main,
)
from benchmarks.run import VerificationError


def _make_fixture() -> _Fixture:
    source = Image.new("RGB", (10, 10), "white")
    target, control = Image.new("L", source.size), Image.new("L", source.size)
    for pixel in ((0, 0), (5, 5), (9, 9)):
        source.putpixel(pixel, (0, 0, 0))
        target.putpixel(pixel, 255)
    for pixel in ((1, 1), (8, 8)):
        source.putpixel(pixel, (0, 0, 0))
        control.putpixel(pixel, 255)
    return _Fixture(_encode(source, "PNG"), target, control)


class KoreanOcrTests(unittest.TestCase):
    def test_font_missing_required_hangul_is_rejected(self):
        latin = ImageFont.load_default(size=24)
        with self.assertRaisesRegex(ValueError, "missing a required glyph"):
            _verify_glyphs(latin, _Case("test", 24, ((("계좌", False),),)))

    def test_scores_clipped_padding_and_overlapping_boxes_as_pixel_union(self):
        score = _score(
            _make_fixture(),
            [Region(0, 0, 2, 2), Region(1, 1, 2, 2), Region(4, 4, 6, 6)],
        )
        self.assertEqual(
            score,
            {
                "regions": 3,
                "target_covered_pixels": 2,
                "target_missed_pixels": 1,
                "control_covered_pixels": 1,
            },
        )

    def test_naturally_black_glyphs_are_misses_without_ocr_regions(self):
        score = _score(_make_fixture(), [])
        self.assertEqual(score["target_covered_pixels"], 0)
        self.assertEqual(score["target_missed_pixels"], 3)
        self.assertEqual(score["control_covered_pixels"], 0)

    def test_equal_pixel_output_must_still_be_rgb_png(self):
        fixture = _make_fixture()
        with Image.open(BytesIO(fixture.data)) as source:
            bitmap = _encode(source, "BMP")
        with (
            patch("benchmarks.qualify_korean_ocr.image.redact", return_value=bitmap),
            self.assertRaises(VerificationError),
        ):
            _score(fixture, [])

    def test_verifies_supplied_png_without_repainting(self):
        fixture = _make_fixture()
        with patch("benchmarks.qualify_korean_ocr.image.redact") as redact:
            self.assertEqual(
                _score(fixture, [], output=fixture.data)["target_missed_pixels"], 3
            )
        redact.assert_not_called()

    def test_rejected_png_retains_completed_timings_outside_qualified_summary(self):
        failures = []
        with (
            TemporaryDirectory() as directory,
            patch.dict(environ, {}),
            patch.object(comparison, "_LOCK", Path(directory) / "timing.lock"),
            patch.object(comparison, "_load", return_value=lambda data: []),
            patch.object(comparison, "_score", side_effect=VerificationError),
        ):
            result = comparison._measure(
                "veilkit-vision-word",
                Path(directory),
                [(_Case("test", 12, ()), _make_fixture())],
                failures,
                1,
                0,
            )
        self.assertEqual(result["completed_samples"], 0)
        self.assertIsNone(result["pooled_detect_to_png_p95_ns"])
        self.assertEqual(
            [failure["stage"] for failure in failures], ["first_detection", "sample"]
        )
        for failure in failures:
            self.assertEqual(failure["failed_step"], "pixel_oracle")
            self.assertEqual(failure["error_type"], "VerificationError")
            self.assertGreater(failure["detect_ns"], 0)
            self.assertGreaterEqual(failure["detect_to_png_ns"], failure["detect_ns"])

    def test_invalid_language_is_rejected_without_echoing_input(self):
        invalid = "probe@example.test"
        stderr = StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as exit_context:
            main(["--font", "unused.ttf", "--language", invalid])
        self.assertEqual(exit_context.exception.code, 2)
        self.assertNotIn(invalid, stderr.getvalue())

    def test_measures_successful_calls_even_when_ocr_misses_the_target(self):
        with patch(
            "benchmarks.qualify_korean_ocr.image.detect_regions", return_value=[]
        ) as detect:
            report = _measure(
                _Case("test", 12, ()),
                _make_fixture(),
                language="kor+eng",
                samples=2,
                warmups=1,
            )
        self.assertEqual(detect.call_count, 3)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(len(report["samples_ns"]), 2)
        self.assertEqual(report["p95_ns"], max(report["samples_ns"]))
        self.assertEqual(len(report["coverage_samples"]), 2)
        self.assertTrue(
            all(
                score["target_missed_pixels"] == 3
                for score in report["coverage_samples"]
            )
        )
