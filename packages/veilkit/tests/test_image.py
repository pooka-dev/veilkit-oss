import unittest
from base64 import b64decode, b64encode
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

try:
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo
except ImportError as error:
    raise unittest.SkipTest("Install veilkit[image]") from error

from veilkit import (
    KeysetAuthenticationError,
    KeysetNotFoundError,
    KeysetStore,
    LocalKeysetSession,
    SQLiteKeysetStore,
    image,
    unveil,
    veil,
)
from veilkit._tokens import _artifact_keyset_digest
from veilkit.image._pixels import _POINT


def make_png() -> bytes:
    source = Image.new("RGBA", (100, 30), (255, 0, 0, 0))
    metadata = PngInfo()
    metadata.add_text("Author", "metadata@example.org")
    output = BytesIO()
    source.save(output, "PNG", pnginfo=metadata)
    return output.getvalue()


class ImageTests(unittest.TestCase):
    def test_parse_exposes_oriented_rgb_pixels_for_region_selection(self):
        self.assertIs(image.parse, image.parsing.parse)
        with image.parse(make_png()) as parsed:
            self.assertEqual(
                (parsed.size, parsed.mode, parsed.info), ((100, 30), "RGB", {})
            )
            self.assertEqual(parsed.getpixel((2, 3)), (255, 255, 255))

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


class ImageRestorationTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.path = directory / "images.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)
        self.regions = [image.Region(2, 3, 6, 7)]

    def test_pixel_mode_stores_the_union_of_covered_pixels_without_metadata(self):
        metadata = PngInfo()
        metadata.add_text("Author", "synthetic-metadata@example.invalid")
        buffer = BytesIO()
        with Image.new("RGB", (14, 9), (72, 206, 162)) as source:
            source.save(buffer, format="PNG", pnginfo=metadata)
        original = buffer.getvalue()
        regions = [
            image.Region(1, 1, 3, 3),
            image.Region(2, 2, 4, 4),
            image.Region(10, 6, 12, 8),
        ]
        masked = image.veil(
            original, self.store, regions=regions, padding=0, restore_mode="pixels"
        )
        self.assertEqual(masked.data, image.redact(original, regions, padding=0))

        digest = _artifact_keyset_digest(masked.keyset_id, masked.data, kind="image")
        storage_id = digest[:32]
        saved = self.store._load_record(storage_id)
        self.assertEqual(len(saved.entries), 1)
        self.assertEqual(saved.entries[0].data_type, "image_pixels")
        record = saved.entries[0].original
        self.assertTrue(record.startswith(digest))
        patch_bytes = b64decode(record[len(digest) * 2 :])
        self.assertEqual(_POINT.unpack_from(patch_bytes), (1, 1))
        with Image.open(BytesIO(patch_bytes[_POINT.size :])) as patch:
            self.assertEqual(patch.getpixel((0, 0)), (72, 206, 162, 255))
            self.assertEqual(patch.getpixel((5, 4)), (0, 0, 0, 0))
            self.assertEqual(patch.getchannel("A").histogram()[-1], 11)

        restored = image.unveil(masked.data, masked.keyset_id, self.store)
        with (
            Image.open(BytesIO(restored)) as output,
            image.parse(original) as normalized,
        ):
            self.assertEqual(output.tobytes(), normalized.tobytes())
            self.assertEqual(output.info, {})

    @unittest.skipUnless(find_spec("cryptography"), "Install veilkit[encryption]")
    def test_local_task_enforces_minimum_image_data_by_default(self):
        source = make_png()
        with LocalKeysetSession() as room, room.task() as task:
            for writer in (task.writer, SimpleNamespace(_save=task.writer._save)):
                with self.assertRaisesRegex(PermissionError, "whole-file snapshots"):
                    image.veil(source, writer, regions=self.regions)
            masked = image.veil(source, task.writer, regions=[], restore_mode="pixels")
            self.assertEqual(
                image.unveil(masked.data, masked.keyset_id, task.reader), masked.data
            )
            with self.assertRaises(KeysetNotFoundError):
                image.unveil(masked.data + b"\x00", masked.keyset_id, task.reader)
        with LocalKeysetSession() as room, room.task(allow_file_snapshots=True) as task:
            masked = image.veil(source, task.writer, regions=self.regions)
            self.assertEqual(
                image.unveil(masked.data, masked.keyset_id, task.reader), source
            )

    @unittest.skipUnless(
        find_spec("veilkit_native_formats"), "Install the native formats wheel"
    )
    def test_rust_pixel_mode_restores_normalized_png(self):
        metadata = PngInfo()
        metadata.add_text("Comment", "a" * (1024 * 1024 + 1), zip=True)
        buffer = BytesIO()
        with Image.new("RGB", (14, 9), (23, 45, 67)) as source:
            source.save(buffer, format="PNG", pnginfo=metadata)
        source_png = buffer.getvalue()
        masked = image.veil(
            source_png,
            self.store,
            regions=self.regions,
            pixel_engine="rust",
            restore_mode="pixels",
        )
        native_mask = image.redact(source_png, self.regions, pixel_engine="rust")
        native_rgb = image.redact(source_png, [], pixel_engine="rust")
        with (
            Image.open(BytesIO(masked.data)) as output,
            Image.open(BytesIO(native_mask)) as expected,
        ):
            self.assertEqual(output.tobytes(), expected.tobytes())
        restored = image.unveil(masked.data, masked.keyset_id, self.store)
        with (
            Image.open(BytesIO(restored)) as output,
            Image.open(BytesIO(native_rgb)) as normalized,
        ):
            self.assertEqual(output.tobytes(), normalized.tobytes())

    def test_round_trip_recovers_exact_original_and_keeps_snapshot_out_of_text(self):
        source = make_png()
        result = image.veil(source, self.store, regions=self.regions, padding=0)
        self.assertEqual(result.data, image.redact(source, self.regions, padding=0))
        self.assertNotIn(b"metadata@example.org", result.data)
        self.assertEqual(
            image.restoration.unveil(result.data, result.keyset_id, self.store), source
        )
        token = f"[[veilkit:{result.keyset_id}:1]]"
        with self.assertRaises(KeysetNotFoundError):
            unveil(token, result.keyset_id, self.store)

    def test_modified_outputs_and_unrelated_keysets_are_rejected(self):
        result = image.veil(make_png(), self.store, regions=self.regions)
        modified = result.data[:-1] + bytes([result.data[-1] ^ 1])
        with self.assertRaisesRegex(KeysetNotFoundError, "No image keyset matches"):
            image.unveil(modified, result.keyset_id, self.store)

        text = veil("test@example.org", self.store)
        with self.assertRaisesRegex(KeysetNotFoundError, "No image keyset matches"):
            image.unveil(result.data, text.keyset_id, self.store)

    def test_failed_mask_does_not_save_the_original(self):
        store = Mock(spec=KeysetStore)
        with self.assertRaisesRegex(ValueError, "Region extends outside"):
            image.veil(make_png(), store, regions=[image.Region(0, 0, 101, 10)])
        store._save.assert_not_called()

    def test_veil_checks_the_actual_buffer_size_of_bytes_subclasses(self):
        class ShortBytes(bytes):
            def __len__(self):
                return 1

        source = make_png()
        store = Mock(spec=KeysetStore)
        with (
            patch.object(image.masking, "_FILE_LIMIT", len(source)),
            self.assertRaisesRegex(ValueError, "input limit"),
        ):
            image.veil(ShortBytes(source + b"\x00"), store, regions=self.regions)
        store._save.assert_not_called()
        result = image.veil(ShortBytes(source), self.store, regions=self.regions)
        self.assertEqual(
            image.unveil(result.data, result.keyset_id, self.store), source
        )

    @unittest.skipUnless(find_spec("cryptography"), "Install veilkit[encryption]")
    def test_encrypted_store_recovers_after_reopening_with_the_same_key(self):
        path = self.path.with_name("encrypted.sqlite3")
        key = bytes(range(32))
        output = BytesIO()
        with Image.new("RGB", (20, 12), "red") as original:
            exif = original.getexif()
            exif[274] = 6
            original.save(output, "JPEG", exif=exif)
        source = output.getvalue()
        result = image.veil(
            source, SQLiteKeysetStore(path, key=key), regions=self.regions
        )
        self.assertNotIn(b64encode(source), path.read_bytes())
        reopened = SQLiteKeysetStore(path, key=key)
        self.assertEqual(image.unveil(result.data, result.keyset_id, reopened), source)
        with self.assertRaises(KeysetAuthenticationError):
            SQLiteKeysetStore(path, key=bytes(reversed(key)))
