import subprocess
import unittest
from io import BytesIO
from unittest.mock import patch

from veilkit import ocr


class TesseractTests(unittest.TestCase):
    def test_tsv_uses_words_and_preserves_line_boundaries(self):
        header = (
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num"
            "\tleft\ttop\twidth\theight\tconf\ttext"
        )
        output = (
            f"{header}\n"
            "4\t1\t1\t1\t1\t0\t0\t0\t40\t20\t-1\t\n"
            "5\t1\t1\t1\t1\t1\t1\t2\t3\t4\t82\tsample@example.org\n"
            "5\t1\t1\t1\t2\t1\t7\t8\t9\t10\t93\tLabel\n"
        ).encode()
        with patch(
            "veilkit.ocr.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout=output, stderr=b""),
        ) as run:
            words = tuple(ocr.Tesseract(languages="eng+kor")(b"image"))
        self.assertEqual(
            words,
            (
                ocr.Word("sample@example.org", (1, 2, 4, 6), 1, 0.82),
                ocr.Word("Label", (7, 8, 16, 18), 2, 0.93),
            ),
        )
        self.assertNotIn("example.org", repr(words))
        self.assertEqual(
            run.call_args.args[0],
            [
                "tesseract",
                "stdin",
                "stdout",
                "-l",
                "eng+kor",
                "--psm",
                "3",
                "-c",
                "tessedit_create_tsv=1",
            ],
        )
        self.assertEqual(run.call_args.kwargs["input"], b"image")

    def test_tesseract_timeout_is_reported_without_recognized_text(self):
        with (
            patch(
                "veilkit.ocr.subprocess.run",
                side_effect=subprocess.TimeoutExpired(
                    ["tesseract"],
                    1,
                    output=b"sample@example.org",
                ),
            ),
            self.assertRaisesRegex(ocr.OCRError, "^Tesseract recognition timed out$"),
        ):
            ocr.Tesseract(timeout=1)(b"image")

    def test_successfully_exited_engine_cannot_silently_drop_a_language(self):
        result = subprocess.CompletedProcess(
            [], 0, stdout=b"", stderr=b"Failed loading language 'kor'"
        )
        with (
            patch("veilkit.ocr.subprocess.run", return_value=result),
            self.assertRaisesRegex(ocr.OCRError, "all requested language data"),
        ):
            ocr.Tesseract(languages="eng+kor")(b"image")


class ImageOCRTests(unittest.TestCase):
    def setUp(self):
        try:
            from PIL import Image
        except ModuleNotFoundError:
            self.skipTest("Install veilkit[image]")
        from veilkit import image

        self.image = image
        self.pillow = Image
        output = BytesIO()
        with Image.new("RGB", (120, 30), "white") as page:
            page.paste("red", (5, 5, 75, 15))
            page.save(output, format="PNG")
        self.source = output.getvalue()

    def test_multiword_match_becomes_a_reviewable_region_and_applies_pixel_mask(self):
        def recognize(png):
            with self.pillow.open(BytesIO(png)) as pixels:
                self.assertEqual(pixels.size, (120, 30))
            return (
                ocr.Word("4111", (5, 5, 20, 15), 1, 0.91),
                ocr.Word("1111", (23, 5, 38, 15), 1, 0.65),
                ocr.Word("1111", (42, 5, 55, 15), 1, 0.93),
                ocr.Word("1111", (60, 5, 75, 15), 1, 0.92),
                ocr.Word("public", (80, 5, 100, 15), 2, 0.90),
            )

        matches = self.image.preview_ocr(self.source, recognizer=recognize)
        self.assertEqual(
            matches, (ocr.Match("CARD", self.image.Region(3, 3, 77, 17), 0.65),)
        )
        result = self.image.redact(
            self.source, [match.region for match in matches], padding=0
        )
        with self.image.parse(result) as pixels:
            self.assertEqual(pixels.getpixel((10, 10)), (0, 0, 0))
            self.assertEqual(pixels.getpixel((80, 10)), (255, 255, 255))

    def test_invalid_coordinates_raise_and_lines_are_kept_separate(self):
        def invalid(_):
            return [ocr.Word("example@example.org", (1, 1, 121, 10), 0)]

        with self.assertRaisesRegex(ocr.OCRError, "outside"):
            self.image.preview_ocr(self.source, recognizer=invalid)

        def separate(_):
            return [
                ocr.Word("4111 1111", (1, 1, 30, 10), 1),
                ocr.Word("1111 1111", (1, 13, 30, 24), 2),
            ]

        self.assertEqual(self.image.preview_ocr(self.source, recognizer=separate), ())

    def test_builtins_off_rejects_number_options_before_recognition(self):
        from veilkit import Policy

        def unused(_):
            self.fail("recognizer ran")

        for options in ({"numbers": True}, {"nouns": True}):
            with (
                self.subTest(options=options),
                self.assertRaisesRegex(ValueError, "builtins"),
            ):
                self.image.preview_ocr(
                    self.source,
                    recognizer=unused,
                    policy=Policy(builtins=False),
                    **options,
                )

    def test_nonfinite_confidence_is_rejected(self):
        for confidence in (float("nan"), float("inf"), float("-inf")):
            with (
                self.subTest(confidence=confidence),
                self.assertRaisesRegex(ocr.OCRError, "confidence must be between 0 and 1"),
            ):
                self.image.preview_ocr(
                    self.source,
                    recognizer=lambda _: [ocr.Word("synthetic", (1, 1, 10, 10), 0, confidence)],
                )

    def test_negative_or_decreasing_line_numbers_are_rejected(self):
        for lines in ((-1,), (2, 1)):
            with (
                self.subTest(lines=lines),
                self.assertRaisesRegex(ocr.OCRError, "invalid text or reading order"),
            ):
                self.image.preview_ocr(
                    self.source,
                    recognizer=lambda _: [
                        ocr.Word("synthetic", (1, 1, 10, 10), line) for line in lines
                    ],
                )
