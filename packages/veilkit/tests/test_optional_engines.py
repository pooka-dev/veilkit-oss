"""Regression coverage for the optional engines and their public APIs."""

import csv as std_csv
import unittest
from codecs import BOM_UTF8
from importlib.util import find_spec
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from veilkit import (
    Policy,
    DictionaryMatcher,
    SQLiteKeysetStore,
    csv,
    detect,
    markdown,
    veil,
    unveil,
)

# These samples use South Korean phone numbers.
KR = Policy.kr()


class OptionalTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.store = SQLiteKeysetStore(Path(directory) / "keys.sqlite3", plaintext=True)


class NativeInstallHintTests(OptionalTests):
    def test_missing_native_formats_wheel_names_the_matching_release(self):
        with (
            patch.dict("sys.modules", {"veilkit_native_formats": None}),
            self.assertRaisesRegex(
                ImportError,
                r"download the veilkit-native-formats wheel for v\S+ from "
                r"https://github\.com/pooka-dev/veilkit-oss/releases/tag/v\S+",
            ),
        ):
            csv.veil(b"email\nuser@example.org\n", self.store)

    def test_install_hint_without_distribution_metadata(self):
        from importlib.metadata import PackageNotFoundError

        from veilkit import _native_formats

        with patch.object(_native_formats, "version", side_effect=PackageNotFoundError):
            self.assertEqual(
                _native_formats.install_hint("veilkit-native-xlsx"),
                "download the matching veilkit-native-xlsx wheel from "
                "https://github.com/pooka-dev/veilkit-oss/releases",
            )


@unittest.skipUnless(find_spec("ahocorasick"), "Install veilkit[dictionary]")
class DictionaryTests(OptionalTests):
    def test_exact_unicode_overlap_and_rules_restore(self):
        source = "김예시이름 / user@example.org / PUBLIC"
        matcher = DictionaryMatcher(["김예시", "예시이름", "ample.org", "public"])
        spans = [
            (source[match.start : match.end], match.kind)
            for match in detect(source, dictionary=matcher)
        ]
        self.assertEqual(
            spans, [("김예시이름", "DICTIONARY"), ("user@example.org", "EMAIL")]
        )
        masked = veil(source, self.store, dictionary=matcher)
        self.assertNotIn("김예시", masked.text)
        self.assertIn("PUBLIC", masked.text)
        self.assertEqual(unveil(masked.text, masked.keyset_id, self.store), source)

    def test_dictionary_overlap_joins_two_rule_spans_with_rule_priority(self):
        source = "user@example.org 010-0000-7319"
        matcher = DictionaryMatcher(["org 010"])
        spans = detect(source, dictionary=matcher, policy=KR)
        self.assertEqual(
            [(match.start, match.end, match.kind) for match in spans],
            [(0, len(source), "EMAIL")],
        )


@unittest.skipUnless(find_spec("kiwipiepy"), "Install kiwipiepy")
class NounDetectionTests(OptionalTests):
    def test_local_korean_analyzer_round_trips_nouns_and_numbers(self):
        source = "🙂 고양이가 산책을 했다. 눈금은 -3.5였다."
        matches = detect(source, nouns=True, numbers=True)
        self.assertIn(
            ("NOUN", "고양이"), [(m.kind, source[m.start : m.end]) for m in matches]
        )
        masked = veil(source, self.store, nouns=True, numbers=True)
        self.assertNotIn("고양이", masked.text)
        self.assertNotIn("-3.5", masked.text)
        self.assertIn("가", masked.text)
        self.assertEqual(unveil(masked.text, masked.keyset_id, self.store), source)


@unittest.skipUnless(
    find_spec("veilkit_native_formats"), "Install the optional native-format wheel"
)
class NativeFormatTests(OptionalTests):
    def test_length_preserves_csv_field_lengths_and_original_bytes(self):
        source = BOM_UTF8 + 'Name,Keep\r\n홍예시,42\r\n"Jane, Example",18\r\n'.encode()
        masked = csv.veil(
            source, self.store, columns=(1, 1), mode="all", token_mode="length"
        )
        self.assertEqual(
            list(std_csv.reader(StringIO(masked.data.decode("utf-8-sig")))),
            [["Name", "Keep"], ["XXX", "42"], ["X" * len("Jane, Example"), "18"]],
        )
        self.assertEqual(
            csv.unveil(masked.data, masked.keyset_id, self.store, token_mode="length"),
            source,
        )

    def test_length_preserves_markdown_emphasis_and_code(self):
        source = b"**Diagnosis:** _sample condition_.\n\n`keep`\n"
        policy = Policy(regions=["EU"])
        length = len("sample condition")
        masked = markdown.veil(source, self.store, policy=policy, token_mode="length")
        self.assertEqual(
            masked.data, b"**Diagnosis:** _" + b"X" * length + b"_.\n\n`keep`\n"
        )
        self.assertEqual(
            markdown.unveil(
                masked.data, masked.keyset_id, self.store, token_mode="length"
            ),
            source,
        )
        whole = markdown.veil(
            b"**note**.\n", self.store, mode="all", token_mode="length"
        )
        self.assertEqual(whole.data, b"**XXXX**.\n")

    def test_length_rejects_markdown_link_collisions_before_saving(self):
        source = b"User [aa@example.org].\n\n[XXXXXXXXXXXXXX]: /details\n"
        with (
            patch.object(self.store, "_save") as save,
            self.assertRaisesRegex(ValueError, "changes CommonMark structure"),
        ):
            markdown.veil(source, self.store, token_mode="length")
        save.assert_not_called()

        keyed = markdown.veil(source, self.store)
        self.assertNotIn(b"aa@example.org", keyed.data)

    def test_length_restores_empty_csv_and_markdown_files(self):
        for adapter in (csv, markdown):
            with self.subTest(adapter=adapter.__name__):
                masked = adapter.veil(b"", self.store, token_mode="length")
                restored = adapter.unveil(
                    masked.data, masked.keyset_id, self.store, token_mode="length"
                )
                self.assertEqual(restored, b"")

    def test_policy_for_csv_and_markdown(self):
        policy = Policy(regions=["EU"])
        csv_data = b"Note,Amount\r\nCookie ID: sample-cookie,25.5\r\n"
        result = csv.veil(csv_data, self.store, policy=policy)
        self.assertNotIn(b"sample-cookie", result.data)
        self.assertIn(b"25.5", result.data)
        self.assertEqual(csv.unveil(result.data, result.keyset_id, self.store), csv_data)

        source = (
            b"## Regular heading\n\nDiagnosis: sample condition\n\n"
            b"Some **bold text** with \x60code\x60.\n"
        )
        for mode in ("detect", "all"):
            with self.subTest(mode=mode):
                result = markdown.veil(source, self.store, policy=policy, mode=mode)
                self.assertNotIn(b"sample condition", result.data)
                self.assertEqual(b"Regular heading" in result.data, mode == "detect")
                self.assertIn(b"**", result.data)
                self.assertIn(b"\x60code\x60", result.data)
                self.assertEqual(markdown.unveil(result.data, result.keyset_id, self.store), source)

    def test_markdown_detection_across_emphasis_and_whole_prose_boundaries(self):
        policy = Policy(regions=["EU"])
        for source in (
            b"**Diagnosis:** sample condition\n",
            b"Diagnosis: **sample condition**\n",
            b"**Diagnosis:** _sample condition_.\n",
            b"Diagnosis: _sample_ condition.\n",
        ):
            with self.subTest(source=source):
                result = markdown.veil(source, self.store, policy=policy)
                self.assertNotIn(b"sample", result.data)
                self.assertNotIn(b"condition", result.data)
                self.assertEqual(result.data.count(b"_"), source.count(b"_"))
                self.assertEqual(result.data.count(b"*"), source.count(b"*"))
                self.assertEqual(
                    markdown.unveil(result.data, result.keyset_id, self.store), source
                )

        source = b"This is _private_.\n"
        result = markdown.veil(source, self.store, mode="all")
        self.assertNotIn(b"This is", result.data)
        self.assertNotIn(b"private", result.data)
        self.assertTrue(result.data.endswith(b"_.\n"))
        self.assertEqual(markdown.unveil(result.data, result.keyset_id, self.store), source)

        source = "A 😀_Casey_😀 Z\n".encode()
        result = markdown.veil(source, self.store, mode="all")
        self.assertNotIn(b"Casey", result.data)
        self.assertIn("😀_".encode(), result.data)
        self.assertIn("_😀".encode(), result.data)
        self.assertEqual(markdown.unveil(result.data, result.keyset_id, self.store), source)

    def test_markdown_policy_reports_missing_group_support(self):
        with (
            patch(
                "veilkit.documents.markdown._native_formats.load",
                return_value=SimpleNamespace(),
            ),
            self.assertRaisesRegex(ImportError, "veilkit-native-formats wheel released with"),
        ):
            markdown.veil(b"Name: Avery Example", self.store, policy=Policy())

    def test_number_detection_preserves_native_csv_and_markdown_syntax(self):
        csv_data = b'Amount,Unit\r\n"-1,234.56",kg\r\n'
        masked_csv = csv.veil(csv_data, self.store, numbers=True)
        self.assertNotIn(b"1,234.56", masked_csv.data)
        self.assertEqual(
            csv.unveil(masked_csv.data, masked_csv.keyset_id, self.store), csv_data
        )

        markdown_data = b"The amount is -1,234.56. `3.4` stays as code.\n"
        masked_markup = markdown.veil(markdown_data, self.store, numbers=True)
        self.assertNotIn(b"1,234.56", masked_markup.data)
        self.assertIn(b"`3.4`", masked_markup.data)
        self.assertEqual(
            markdown.unveil(masked_markup.data, masked_markup.keyset_id, self.store),
            markdown_data,
        )

    def test_csv_scopes_quoted_utf8_fields_and_keeps_the_header(self):
        source = (
            BOM_UTF8
            + 'a@example.org,note\r\n"김 user@example.org","one,\r\ntwo"\r\n'.encode()
        )
        masked = csv.veil(source, self.store, columns=(1, 1))
        records = list(std_csv.reader(StringIO(masked.data.decode("utf-8-sig"))))
        self.assertEqual(records[0], ["a@example.org", "note"])
        self.assertEqual(records[1][1], "one,\r\ntwo")
        self.assertNotIn(b"user@example.org", masked.data)
        restored = csv.unveil(masked.data, masked.keyset_id, self.store)
        self.assertTrue(restored.startswith(BOM_UTF8))
        self.assertEqual(
            list(std_csv.reader(StringIO(restored.decode("utf-8-sig")))),
            list(std_csv.reader(StringIO(source.decode("utf-8-sig")))),
        )
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            csv.veil(b"one,two\none", self.store)
        for malformed in (b'one,two\n"a@example.org"suffix,public\n', b'"unterminated'):
            with (
                self.subTest(malformed=malformed),
                self.assertRaisesRegex(ValueError, "quoting|Unclosed CSV field"),
            ):
                csv.veil(malformed, self.store)

    def test_markdown_roundtrip_keeps_code_and_link_markup(self):
        source = "## 메일 user@example.org\r\n\r\n**support@example.org**\r\n\r\n`code@example.org` [link](mailto:link@example.org)\r\n".encode()
        output = markdown.veil(source, self.store)
        self.assertNotIn(b"user@example.org", output.data)
        self.assertNotIn(b"support@example.org", output.data)
        self.assertIn(
            b"`code@example.org` [link](mailto:link@example.org)", output.data
        )
        self.assertEqual(
            markdown.unveil(output.data, output.keyset_id, self.store), source
        )

    def test_csv_distinguishes_a_file_bom_from_a_literal_leading_bom(self):
        rows = "\ufeffheader,email\r\npublic,user@example.org\r\n"
        for encoded in (
            BOM_UTF8 + rows.encode(),
            b'"' + BOM_UTF8 + b'header",email\r\npublic,user@example.org\r\n',
        ):
            with self.subTest(transport_bom=encoded.startswith(BOM_UTF8)):
                output = csv.veil(encoded, self.store)
                restored = csv.unveil(output.data, output.keyset_id, self.store)
                self.assertEqual(
                    restored.startswith(BOM_UTF8), encoded.startswith(BOM_UTF8)
                )
                self.assertEqual(
                    list(std_csv.reader(StringIO(restored.decode("utf-8-sig")))),
                    [["\ufeffheader", "email"], ["public", "user@example.org"]],
                )

    def test_csv_rejects_inputs_whose_restored_records_would_exceed_the_limit(self):
        # The first ending is reused, so the later LF grows to CRLF on restore.
        near_limit = b"h\r\n" + b"x" * (16 * 1024 * 1024 - 4) + b"\n"
        with self.assertRaisesRegex(ValueError, "16 MiB output limit"):
            csv.veil(near_limit, self.store, header=False, mode="all")

    def test_csv_keeps_line_endings_and_a_missing_final_newline(self):
        for source in (
            b"name,email\na,user@example.org\n",
            b"name,email\r\na,user@example.org\r\n",
            b"name,email\ra,user@example.org\r",
            b"name,email\na,user@example.org",
            b'"one\r\ntwo",email\na,user@example.org\n',
        ):
            with self.subTest(source=source):
                masked = csv.veil(source, self.store)
                self.assertNotIn(b"user@example.org", masked.data)
                self.assertEqual(masked.data.endswith(b"\n"), source.endswith(b"\n"))
                self.assertEqual(masked.data.count(b"\r\n"), source.count(b"\r\n"))
                self.assertEqual(
                    csv.unveil(masked.data, masked.keyset_id, self.store), source
                )
        exact = b"x" * (16 * 1024 * 1024 - 1) + b"\n"
        masked = csv.veil(exact, self.store, header=False, mode="all")
        self.assertEqual(
            csv.unveil(masked.data, masked.keyset_id, self.store, header=False), exact
        )

    def test_markdown_tight_list_masks_literal_text(self):
        source = b"- user@example.org\n- `code@example.org`\n"
        output = markdown.veil(source, self.store)
        self.assertNotIn(b"user@example.org", output.data)
        self.assertIn(b"`code@example.org`", output.data)
        self.assertEqual(
            markdown.unveil(output.data, output.keyset_id, self.store), source
        )

    def test_markdown_mid_word_emphasis_keeps_its_markers(self):
        # Detection reads the rendered word, so the whole word is veiled.
        source = b"prefix*user@example.org*suffix\n"
        for policy in (None, Policy()):
            with self.subTest(policy=policy):
                output = markdown.veil(source, self.store, policy=policy)
                token = "veilkit-" + output.keyset_id + "-{}-token"
                self.assertEqual(
                    output.data,
                    "*".join(token.format(index) for index in (1, 2, 3)).encode()
                    + b"\n",
                )
                self.assertEqual(
                    markdown.unveil(output.data, output.keyset_id, self.store), source
                )

    def test_markdown_default_policy_reads_labels_across_emphasis(self):
        for source in (b"**Name:** Avery Example\n", b"Name: **Avery** Example\n"):
            for policy in (None, Policy()):
                with self.subTest(source=source, policy=policy):
                    output = markdown.veil(source, self.store, policy=policy)
                    self.assertNotIn(b"Avery", output.data)
                    self.assertNotIn(b"Example", output.data)
                    self.assertEqual(
                        markdown.unveil(output.data, output.keyset_id, self.store),
                        source,
                    )

    @unittest.skipUnless(find_spec("PIL"), "Install veilkit[image]")
    def test_native_png_matches_the_rotated_alpha_and_padding_oracle(self):
        from PIL import Image
        from PIL.PngImagePlugin import PngInfo
        from veilkit import image

        source = Image.new("RGBA", (12, 8), (10, 61, 244, 130))
        source.putpixel((1, 1), (110, 130, 150, 255))
        exif = source.getexif()
        exif[274] = 6
        info = PngInfo()
        info.add_text("Author", "metadata@example.org")
        data = BytesIO()
        source.save(data, "PNG", exif=exif, pnginfo=info)
        regions = [image.Region(1, 2, 6, 3)]
        native = image.redact(data.getvalue(), regions, padding=1, pixel_engine="rust")
        expected = image.redact(data.getvalue(), regions, padding=1)
        with (
            Image.open(BytesIO(native)) as output,
            Image.open(BytesIO(expected)) as reference,
        ):
            self.assertEqual(output.size, (8, 12))
            self.assertEqual(output.tobytes(), reference.tobytes())
            self.assertEqual(output.info, {})
        reversible = image.veil(
            data.getvalue(), self.store, regions=regions, padding=1, pixel_engine="rust"
        )
        self.assertEqual(reversible.data, native)
        self.assertEqual(
            image.unveil(reversible.data, reversible.keyset_id, self.store),
            data.getvalue(),
        )
        with self.assertRaisesRegex(TypeError, "regions"):
            image.redact(data.getvalue(), pixel_engine="rust")
        animation = BytesIO()
        source.save(
            animation,
            "PNG",
            save_all=True,
            append_images=[Image.new("RGBA", source.size, "red")],
        )
        with self.assertRaisesRegex(ValueError, "single-frame"):
            image.redact(animation.getvalue(), regions, pixel_engine="rust")

    @unittest.skipUnless(find_spec("PIL"), "Install veilkit[image]")
    def test_native_png_rejects_ambiguous_orientation_and_non_rgb_inputs(self):
        from struct import pack

        from PIL import Image
        from PIL.PngImagePlugin import PngInfo
        from veilkit import image

        pixels = Image.new("RGB", (8, 6), "white")
        pixels.putpixel((1, 2), (255, 0, 0))
        regions = [image.Region(6, 2, 7, 3)]
        xmp = PngInfo()
        xmp.add_itxt("XML:com.adobe.xmp", '<rdf:Description tiff:Orientation="2"/>')
        source = BytesIO()
        pixels.save(source, "PNG", pnginfo=xmp)
        with self.assertRaisesRegex(ValueError, "orientation metadata"):
            image.redact(source.getvalue(), regions, padding=0, pixel_engine="rust")

        for entries in (
            (pack(">HHIHxx", 274, 3, 1, 1), pack(">HHIHxx", 274, 3, 1, 2)),
            (pack(">HHII", 274, 4, 1, 2),),
            (pack(">HHII", 256, 4, 2, 4000), pack(">HHIHxx", 274, 3, 1, 2)),
        ):
            tiff = b"MM\x00*\x00\x00\x00\x08" + pack(">H", len(entries))
            source = BytesIO()
            pixels.save(source, "PNG", exif=tiff + b"".join(entries) + b"\x00" * 4)
            with self.assertRaisesRegex(ValueError, "orientation metadata"):
                image.redact(source.getvalue(), regions, padding=0, pixel_engine="rust")

        grayscale = BytesIO()
        Image.new("I;16", (8, 6), 1024).save(grayscale, "PNG")
        with self.assertRaisesRegex(ValueError, "8-bit RGB or RGBA"):
            image.redact(grayscale.getvalue(), regions, padding=0, pixel_engine="rust")
