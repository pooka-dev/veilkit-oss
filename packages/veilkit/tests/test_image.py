import unittest
from io import BytesIO
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

try:
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo
except ImportError as error:
    raise unittest.SkipTest("Install veilkit[image]") from error

from veilkit import _image_ocr, image


def make_png() -> bytes:
    source = Image.new("RGBA", (100, 30), (255, 0, 0, 0))
    metadata = PngInfo()
    metadata.add_text("Author", "metadata@example.org")
    output = BytesIO()
    source.save(output, "PNG", pnginfo=metadata)
    return output.getvalue()


class ImageTests(unittest.TestCase):
    def test_explicit_bounds_overwrite_pixels_and_drop_metadata(self):
        source = make_png()
        with patch("veilkit._image_ocr.select") as ocr:
            data = image.redact(source, [image.Region(2, 3, 6, 7)], padding=0)
        ocr.assert_not_called()
        with Image.open(BytesIO(data)) as output:
            self.assertEqual(
                (output.format, output.mode, output.info), ("PNG", "RGB", {})
            )
            self.assertEqual(output.getpixel((2, 3)), (0, 0, 0))
            self.assertEqual(output.getpixel((5, 6)), (0, 0, 0))
            self.assertEqual(output.getpixel((6, 6)), (255, 255, 255))

    def test_ocr_unites_phone_word_boxes_and_separates_lines(self):
        tsv = (
            "level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\ttext\n"
            "5\t1\t1\t1\t1\t0\t2\t15\t10\tCall\n"
            "5\t1\t1\t1\t1\t20\t2\t10\t10\t010\n"
            "5\t1\t1\t1\t1\t35\t2\t15\t10\t0000\n"
            "5\t1\t1\t1\t1\t55\t2\t15\t10\t0000\n"
            "5\t1\t1\t1\t2\t75\t15\t20\t10\tpublic\n"
        )
        output = CompletedProcess([], 0, tsv.encode(), b"")
        with patch("veilkit.image.run", return_value=output) as ocr:
            self.assertEqual(
                image.detect_regions(make_png(), backend="tesseract"),
                [image.Region(20, 2, 70, 12)],
            )
            masked = image.redact(make_png(), padding=0, backend="tesseract")
        self.assertEqual(ocr.call_args.args[0][:3], ["tesseract", "stdin", "stdout"])
        self.assertTrue(ocr.call_args.kwargs["input"].startswith(b"\x89PNG"))
        with Image.open(BytesIO(masked)) as output:
            self.assertEqual(output.getpixel((69, 11)), (0, 0, 0))
            self.assertEqual(output.getpixel((19, 11)), (255, 255, 255))
            self.assertEqual(output.getpixel((76, 15)), (255, 255, 255))

    def test_regions_use_exif_corrected_orientation(self):
        source = Image.new("RGB", (20, 12), "white")
        exif = source.getexif()
        exif[274] = 6
        output = BytesIO()
        source.save(output, "JPEG", exif=exif)
        transformed = image.redact(
            output.getvalue(), [image.Region(6, 16, 9, 19)], padding=0
        )
        with Image.open(BytesIO(transformed)) as result:
            self.assertEqual(result.size, (12, 20))
            self.assertEqual(result.getpixel((7, 17)), (0, 0, 0))
            self.assertFalse(result.getexif())

    def test_invalid_inputs_and_region_bounds(self):
        with self.assertRaisesRegex(ValueError, "Invalid or unsupported image"):
            image.redact(b"not an image", [])
        with self.assertRaisesRegex(ValueError, "Region extends outside"):
            image.redact(make_png(), [image.Region(1, 1, 101, 3)])
        with self.assertRaisesRegex(ValueError, "Padding"):
            image.redact(make_png(), [], padding=-1)

    def test_ocr_failure_is_reported(self):
        with (
            patch("veilkit.image.run", side_effect=FileNotFoundError),
            self.assertRaisesRegex(RuntimeError, "Local OCR failed"),
        ):
            image.detect_regions(make_png(), backend="tesseract")

    def test_ocr_cannot_silently_drop_a_requested_language(self):
        output = CompletedProcess([], 0, b"", b"Failed loading language 'kor'\n")
        with (
            patch("veilkit.image.run", return_value=output),
            self.assertRaisesRegex(RuntimeError, "requested language data"),
        ):
            image.detect_regions(make_png(), language="kor+eng", backend="tesseract")

    def test_auto_routes_public_ocr_apis_by_platform(self):
        zone = image.Region(20, 2, 70, 12)
        for platform, backend in (
            ("darwin", "_vision"),
            ("linux", "_rapid"),
            ("win32", "_rapid"),
        ):
            with (
                self.subTest(platform=platform),
                patch("veilkit._image_ocr.platform", platform),
                patch.object(_image_ocr, backend, return_value=[zone]) as engine,
                patch("veilkit.image.run") as legacy,
            ):
                self.assertEqual(image.detect_regions(make_png()), [zone])
                masked = image.redact(make_png(), padding=0)
                legacy.assert_not_called()
                self.assertEqual(engine.call_count, 2)
                with Image.open(BytesIO(masked)) as result:
                    self.assertEqual(result.getpixel((69, 11)), (0, 0, 0))
                    self.assertEqual(result.getpixel((19, 11)), (255, 255, 255))

    def test_rapidocr_word_bounds_and_full_line_fallback(self):
        line = ((1, 1), (99, 1), (99, 14), (1, 14))
        public = ((2, 2), (19, 2), (19, 12), (2, 12))
        sensitive = ((24, 2), (91, 3), (91, 11), (23, 13))
        text = "Public demo@example.org"
        fallback = image.Region(1, 1, 99, 14)
        for words, expected in (
            (
                (("Public", 1, public), ("demo@example.org", 1, sensitive)),
                image.Region(21, 1, 99, 14),
            ),
            ((("demo@", 1, sensitive),), fallback),
            (
                (("Public", 1, public), ("demo@example.org", 1, ((float("nan"), 1),))),
                fallback,
            ),
            (
                (("Public", 1, public), ("demo@example.org", 1, ((23, 2), (91, 13)))),
                fallback,
            ),
            (
                (
                    ("Public", 1, public),
                    ("demo@example.org", 1, tuple((x, y + 18) for x, y in sensitive)),
                ),
                fallback,
            ),
            (
                (
                    ("Public", 1, public),
                    ("demo@example.org", 1, ((22, 2), (26, 10), (24, 2), (22, 12))),
                ),
                fallback,
            ),
            (
                (
                    ("Public", 1, public),
                    ("demo@example.org", 1, ((22, 2), (26, 2), (26, 2), (22, 12))),
                ),
                fallback,
            ),
        ):
            output = SimpleNamespace(txts=(text,), boxes=(line,), word_results=(words,))
            self.assertEqual(_image_ocr._rapid_regions(output, (100, 30)), [expected])

    def test_missing_and_unverified_assets_fail_before_ocr(self):
        with (
            patch("veilkit._image_ocr.platform", "win32"),
            patch.dict("os.environ", {"VEILKIT_OCR_MODEL_DIR": ""}),
        ):
            with self.assertRaisesRegex(RuntimeError, "VEILKIT_OCR_MODEL_DIR"):
                image.detect_regions(make_png())
            with TemporaryDirectory() as directory:
                name, size, _ = _image_ocr._MODELS[0]
                (Path(directory) / name).write_bytes(bytes(size))
                with self.assertRaisesRegex(
                    RuntimeError, "Missing or invalid local OCR model"
                ):
                    image.redact(make_png(), model_dir=directory)

    def test_native_timeout_returns_without_starting_a_second_request(self):
        started = Event()
        finish = Event()

        def slow(*_):
            started.set()
            finish.wait(5)
            return []

        with patch("veilkit._image_ocr._vision", side_effect=slow) as engine:
            try:
                with self.assertRaisesRegex(RuntimeError, "timed out"):
                    image.detect_regions(make_png(), backend="vision", timeout=0.1)
                self.assertTrue(started.is_set())
                with self.assertRaisesRegex(RuntimeError, "timed out"):
                    image.redact(make_png(), backend="vision", timeout=0.01)
                self.assertEqual(engine.call_count, 1)
            finally:
                finish.set()
                with _image_ocr._NATIVE_LOCK:
                    pass

    def test_inherited_native_worker_requires_spawn(self):
        with (
            patch("veilkit._image_ocr._native_pid", -1),
            patch("veilkit._image_ocr._vision") as engine,
            self.assertRaisesRegex(RuntimeError, "with spawn"),
        ):
            image.detect_regions(make_png(), backend="vision")
        engine.assert_not_called()

    def test_late_native_error_is_reported_as_timeout(self):
        class ImmediateThread:
            def __init__(self, target, **_):
                self.target = target

            def start(self):
                self.target()

        with (
            patch("veilkit._image_ocr.Thread", ImmediateThread),
            patch("veilkit._image_ocr.monotonic", side_effect=(1.0, 1.0, 1.02, 1.03)),
            patch(
                "veilkit._image_ocr._vision",
                side_effect=_image_ocr._OCRError("engine error"),
            ),
            self.assertRaisesRegex(RuntimeError, "timed out"),
        ):
            image.detect_regions(make_png(), backend="vision", timeout=0.01)

    def test_thin_rapidocr_input_has_a_bounded_processing_canvas(self):
        for dimensions in ((1, 2000), (2000, 1), (20, 3000)):
            with (
                self.subTest(dimensions=dimensions),
                Image.new("RGB", dimensions, "white") as source,
            ):
                canvas, content = _image_ocr._rapid_input(source)
                self.assertGreaterEqual(min(canvas.size), 32)
                self.assertLessEqual(max(canvas.size), 2000)
                self.assertLessEqual(max(canvas.size), 3 * min(canvas.size))
                self.assertTrue(
                    all(
                        axis <= bounds
                        for axis, bounds in zip(content, canvas.size, strict=True)
                    )
                )
        with Image.new("RGB", (760, 210), "white") as source:
            canvas, content = _image_ocr._rapid_input(source)
            self.assertIs(canvas, source)
            self.assertEqual(content, source.size)
