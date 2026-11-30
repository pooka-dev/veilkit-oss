"""Exercise URI views through masking, independent verification and restoration."""

import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import unquote

try:
    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE
except ImportError as exc:
    raise unittest.SkipTest("Install the DOCX extra") from exc

from veilkit import PiiMatch, SQLiteKeysetStore, docx
from veilkit.documents import _office_links


class ExternalLinkTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.store = SQLiteKeysetStore(Path(directory) / "keysets", plaintext=True)

    def source(self, target, values):
        document = Document()
        for value in values:
            document.add_paragraph(value)
        rel = document.part.relate_to(target, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
        data = BytesIO()
        document.save(data)

        def detect(text):
            return [PiiMatch(0, len(text), "ID")] if text in values else []

        return data.getvalue(), rel, detect

    def test_views_replace_the_semantic_value_and_verify_the_exact_candidate(self):
        for original, target in (
            ("John Smith", "https://sample.test/?q=John+Smith"),
            ("John Smith", "https://sample.test/?q=John+Sm%2569th"),
            ("John Smith", "https://sample.test/?q=John%252BSmith"),
            ("John%41 Smith", "https://sample.test/?q=John%41+Smith"),
            ("jane@example.test", "https://sample.test/?u=jane%2540example.test"),
            ("jane@例え.test", "mailto:jane@xn--r8jz45g.test"),
            ("jane@例え.test", "mailto:jane%2540XN--R8JZ45G.test"),
            ("jane%41@example.test", "mailto:jane%41@example.test"),
        ):
            with self.subTest(original=original, target=target):
                data, rel, detect = self.source(target, (original,))
                result = docx.veil(data, self.store, detector=detect)
                masked = Document(BytesIO(result.data))
                token = masked.paragraphs[0].text
                self.assertTrue(token.startswith("[[veilkit:"))
                prefix = target.partition("=")[0] + "=" if "?" in target else "mailto:"
                self.assertEqual(unquote(masked.part.rels[rel].target_ref), prefix + token)
                restored = docx.unveil(result.data, result.keyset_id, self.store)
                self.assertEqual(Document(BytesIO(restored)).part.rels[rel].target_ref, target)
                with (
                    patch.object(_office_links, "mask_target", side_effect=lambda t, *args: t),
                    self.assertRaisesRegex(ValueError, "residual original"),
                ):
                    docx.veil(data, self.store, detector=detect)

    def test_overlapping_raw_and_decoded_hits_cover_the_entire_union(self):
        target = "https://sample.test/Ann%20Lee%20Kim"
        data, rel, detect = self.source(target, ("Ann%20Lee", "Lee Kim"))
        result = docx.veil(data, self.store, detector=detect)
        masked = Document(BytesIO(result.data))
        self.assertRegex(
            unquote(masked.part.rels[rel].target_ref),
            r"^https://sample\.test/\[\[veilkit:[0-9a-f]+:\d+\]\]$",
        )
        restored = docx.unveil(result.data, result.keyset_id, self.store)
        self.assertEqual(Document(BytesIO(restored)).part.rels[rel].target_ref, target)

    def test_unrepresentable_cuts_and_uninspectable_encodings_are_rejected(self):
        for target, value, reason in (
            ("https://sample.test/%41", "41", "part of a percent escape"),
            ("https://sample.test/%2541", "41", "part of a percent escape"),
            ("mailto:jane@xn--.test", "Jane", "invalid punycode label"),
            (
                "mailto:jane@" + "김구님".encode("idna").decode() + ".test",
                "김구",
                "part of a punycode label",
            ),
            ("https://xn--r8jz45g.test/", "例え", "scheme or authority"),
            ("https://sample.test/?u=jane%2525252540example.test", "jane@example.test", "depth"),
        ):
            with self.subTest(target=target):
                data, _, detect = self.source(target, (value,))
                with self.assertRaisesRegex(ValueError, reason):
                    docx.veil(data, self.store, detector=detect)
