"""Opt-in smoke check for the installed platform OCR dependencies."""

import unittest
from io import BytesIO
from os import environ
from pathlib import Path
from shutil import copyfile
from sys import platform
from tempfile import TemporaryDirectory


@unittest.skipUnless(
    environ.get("VEILKIT_TEST_LIVE_OCR") == "1", "Native OCR smoke is opt-in"
)
class NativeOCRTests(unittest.TestCase):
    def test_default_masks_synthetic_text_and_uses_verified_model_bytes(self):
        from PIL import Image, ImageChops, ImageDraw, ImageFont
        from veilkit import _image_ocr, image

        model_dir = None
        if platform in ("win32", "linux"):
            model_dir = Path(self.enterContext(TemporaryDirectory()))
            source = Path(environ["VEILKIT_OCR_MODEL_DIR"])
            for name, *_ in _image_ocr._MODELS:
                copyfile(source / name, model_dir / name)
            blank = BytesIO()
            Image.new("RGB", (420, 130), "white").save(blank, "PNG")
            self.assertEqual(
                image.detect_regions(blank.getvalue(), model_dir=model_dir), []
            )
            for name, *_ in _image_ocr._MODELS:
                (model_dir / name).write_bytes(b"synthetic invalid replacement")

        with Image.new("RGB", (420, 130), "white") as source:
            draw = ImageDraw.Draw(source)
            draw.text(
                (20, 57),
                "qa@example.org",
                fill="black",
                font=ImageFont.load_default(36),
            )
            draw.rectangle((380, 5, 390, 15), fill="blue")
            encoded = BytesIO()
            source.save(encoded, "PNG")
            comparison = ImageChops.invert(source.crop((0, 50, 365, 120)))
            target = comparison.getbbox()

        self.assertIsNotNone(target)
        protected = image.redact(encoded.getvalue(), model_dir=model_dir)
        with Image.open(BytesIO(protected)) as output:
            self.assertEqual(output.getpixel((384, 10)), (0, 0, 255))
            left, top, right, bottom = target
            self.assertEqual(
                output.crop((left, top + 50, right, bottom + 50)).getextrema(),
                ((0, 0), (0, 0), (0, 0)),
            )
