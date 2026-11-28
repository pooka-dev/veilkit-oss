import unittest
from io import BytesIO

try:
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo
except ImportError as error:
    raise unittest.SkipTest("Install veilkit[image]") from error

from veilkit import image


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
        data = image.redact(source, [image.Region(2, 3, 6, 7)], padding=0)
        with Image.open(BytesIO(data)) as output:
            self.assertEqual(
                (output.format, output.mode, output.info), ("PNG", "RGB", {})
            )
            self.assertEqual(output.getpixel((2, 3)), (0, 0, 0))
            self.assertEqual(output.getpixel((5, 6)), (0, 0, 0))
            self.assertEqual(output.getpixel((6, 6)), (255, 255, 255))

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
        with self.assertRaisesRegex(ValueError, "Explicit regions are required"):
            image.redact(make_png(), None)
