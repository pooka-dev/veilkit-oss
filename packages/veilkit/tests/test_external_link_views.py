"""Exercise URI views through masking, independent verification and restoration."""

import json
import unittest
from io import BytesIO
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote, quote_from_bytes, quote_plus, unquote

try:
    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE
except ImportError as exc:
    raise unittest.SkipTest("Install the DOCX extra") from exc

from veilkit import Match, SQLiteKeysetStore, docx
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
            return [Match(0, len(text), "ID")] if text in values else []

        return data.getvalue(), rel, detect

    def test_views_replace_the_semantic_value_and_verify_the_exact_candidate(self):
        for original, prefix, spelling in (
            ("John Smith", "https://sample.test/?q=", "John+Smith"),
            ("John Smith", "https://sample.test/?q=", "John+Sm%2569th"),
            ("John Smith", "https://sample.test/?q=", "John%252BSmith"),
            ("John Smith", "https://sample.test/?route=x%23&name=", "John%2BSmith"),
            ("John Smith", "https://sample.test/people/", "John+Smith"),
            ("John Smith", "https://sample.test/people/", "John%2BSmith"),
            ("John Smith", "https://sample.test/page#", "John+Smith"),
            ("John Smith", "https://sample.test/#/search?q=", "John%2BSmith"),
            ("John%41 Smith", "https://sample.test/?q=", "John%41+Smith"),
            ("jane@example.test", "https://sample.test/?u=", "jane%2540example.test"),
            ("jane@例え.test", "mailto:", "jane@xn--r8jz45g.test"),
            ("jane@例え.test", "mailto:", "jane%2540XN--R8JZ45G.test"),
            ("jane@aé.test", "mailto:", "jane@XN--A-BGA.test"),
            ("jane%41@example.test", "mailto:", "jane%41@example.test"),
            ("정하늘", "https://sample.test/?q=", quote("정하늘")),
            ("정하늘", "https://sample.test/?q=", "%C1%A4%C7%CF%B4%C3"),
            ("홍철", "https://sample.test/?q=", "%C8%AB%C3%B6"),
            ("황호", "https://sample.test/?q=", "%C8%B2%C8%A3"),
            ("홍철", "https://sample.test/?q=", "%25C8%25AB%25C3%25B6"),
            ("갂갃", "https://sample.test/?q=", "%81A%81B"),
            ("Ángel Ruiz", "https://sample.test/?q=", "%C3%81ngel+Ruiz"),
            ("홍철 😀", "https://sample.test/?q=", "%C8%AB%C3%B6+%F0%9F%98%80"),
        ):
            target = prefix + spelling
            with self.subTest(target=target):
                data, rel, detect = self.source(target, (original,))
                result = docx.veil(data, self.store, detector=detect)
                masked = Document(BytesIO(result.data))
                token = masked.paragraphs[0].text
                self.assertTrue(token.startswith("[[veilkit:"))
                self.assertEqual(masked.part.rels[rel].target_ref, prefix + quote(token, safe=""))
                restored = docx.unveil(result.data, result.keyset_id, self.store)
                self.assertEqual(Document(BytesIO(restored)).part.rels[rel].target_ref, target)
                with (
                    patch.object(_office_links, "mask_target", side_effect=lambda t, *args: t),
                    self.assertRaisesRegex(ValueError, "residual original"),
                ):
                    docx.veil(data, self.store, detector=detect)

    def test_utf8_token_wins_when_three_views_match_the_same_range(self):
        prefix = "https://sample.test/?q="
        target = prefix + "Jos%C3%A9+Kim"
        utf8_value = "José Kim"
        for values in permutations((utf8_value, "Jos챕 Kim", "JosÃ© Kim")):
            with self.subTest(values=values):
                data, rel, detect = self.source(target, values)
                result = docx.veil(data, self.store, detector=detect)
                masked = Document(BytesIO(result.data))
                tokens = [paragraph.text for paragraph in masked.paragraphs]
                self.assertTrue(all(token.startswith("[[veilkit:") for token in tokens))
                self.assertEqual(len(set(tokens)), 3)
                expected = prefix + quote(tokens[values.index(utf8_value)], safe="")
                self.assertEqual(masked.part.rels[rel].target_ref, expected)
                restored = docx.unveil(result.data, result.keyset_id, self.store)
                self.assertEqual(Document(BytesIO(restored)).part.rels[rel].target_ref, target)

    def test_unsupported_percent_encodings_fail_before_saving(self):
        for value, spelling, reason in (
            (
                "정하늘",
                quote_from_bytes("정하늘".encode("utf-16-be"), safe=""),
                "non-text percent escapes",
            ),
            ("John Smith", "John%FF%01Smith", "non-text percent escapes"),
            # Standalone bytes avoid a valid CP949 lead/trail pair.
            ("John Smith", "%81", "non-text percent escapes"),
            ("John Smith", "%9D", "non-text percent escapes"),
            ("John Smith", quote_from_bytes("John Smith".encode("utf-16-le"), safe=""), "NUL"),
            ("정하늘", "%uC815%uD558%uB298", "%u escapes"),
            ("정하늘", "%25UC815%25UD558%25UB298", "%u escapes"),
        ):
            for skip_rewrite in (False, True):
                with self.subTest(spelling=spelling, skip_rewrite=skip_rewrite):
                    data, _, detect = self.source("https://sample.test/?q=" + spelling, (value,))
                    rewrite = (lambda target, *args: target) if skip_rewrite else _office_links.mask_target
                    with (
                        patch.object(_office_links, "mask_target", side_effect=rewrite),
                        patch.object(self.store, "_save") as save,
                        patch.object(self.store, "_save_record") as save_record,
                        self.assertRaisesRegex(ValueError, reason),
                    ):
                        docx.veil(data, self.store, detector=detect)
                    save.assert_not_called()
                    save_record.assert_not_called()

    def test_western_link_names_are_masked_and_restored(self):
        cases = [
            ("Ángel Ruiz", "%C1ngel+Ruiz"),
            ("Åsa Berg", "%C5sa+Berg"),
            ("Iñárritu Kim", "I%F1%E1rritu+Kim"),
            ("Œdipe Blanc", "%258Cdipe+Blanc"),
            ("Alice\u0085Smith", "Alice%85Smith"),
        ]
        for encoding, names in (
            (
                "latin-1",
                ("Àlvaro Norte", "Àgata Costa", "Ágata Rios", "Ângela Silva",
                 "Ângelo Sousa", "Ãlvaro Flores", "Änne Weber", "Ängela Roth",
                 "Åke Lund", "Åse Dahl", "Ægir Hansen", "José Martin"),
            ),
            (
                "cp1252",
                ("Œdipe Blanc", "Šime Horvat", "Žan Novak", "Ÿves Martin", "D’Arcy Lane"),
            ),
        ):
            cases.extend((name, quote_plus(name, encoding=encoding)) for name in names)
        prefix = "https://sample.test/?q="
        for name, spelling in cases:
            with self.subTest(spelling=spelling):
                target = prefix + spelling
                data, rel, detect = self.source(target, (name,))
                result = docx.veil(data, self.store, detector=detect)
                masked = Document(BytesIO(result.data))
                token = quote(masked.paragraphs[0].text, safe="")
                self.assertEqual(masked.part.rels[rel].target_ref, prefix + token)
                restored = docx.unveil(result.data, result.keyset_id, self.store)
                self.assertEqual(Document(BytesIO(restored)).part.rels[rel].target_ref, target)
                with (
                    patch.object(_office_links, "mask_target", side_effect=lambda t, *args: t),
                    patch.object(self.store, "_save") as save,
                    patch.object(self.store, "_save_record") as save_record,
                    self.assertRaisesRegex(ValueError, "residual original"),
                ):
                    docx.veil(data, self.store, detector=detect)
                save.assert_not_called()
                save_record.assert_not_called()

    def test_public_legacy_link_is_preserved_next_to_encoded_identity(self):
        prefix = "https://sample.test/?q=%B0%CB%BB%F6&name="
        suffix = "&emoji=%F0%9F%98%80&ref=%7E"
        target = prefix + "%C8%AB%C3%B6" + suffix
        data, rel, detect = self.source(target, ("홍철",))
        result = docx.veil(data, self.store, detector=detect)
        masked = Document(BytesIO(result.data))
        token = quote(masked.paragraphs[0].text, safe="")
        self.assertEqual(masked.part.rels[rel].target_ref, prefix + token + suffix)
        restored = docx.unveil(result.data, result.keyset_id, self.store)
        self.assertEqual(Document(BytesIO(restored)).part.rels[rel].target_ref, target)

    def test_western_match_preserves_adjacent_percent_escapes(self):
        prefix = "https://sample.test/?q=%5B"
        target = prefix + "Jos%E9%5D"
        data, rel, detect = self.source(target, ("José",))
        result = docx.veil(data, self.store, detector=detect)
        masked = Document(BytesIO(result.data))
        token = quote(masked.paragraphs[0].text, safe="")
        self.assertEqual(masked.part.rels[rel].target_ref, prefix + token + "%5D")
        restored = docx.unveil(result.data, result.keyset_id, self.store)
        self.assertEqual(Document(BytesIO(restored)).part.rels[rel].target_ref, target)

    def test_overlapping_raw_and_decoded_hits_cover_the_entire_union(self):
        for raw, name in (
            ("Lee", "Lee"),
            ("%C1%A4%C7%CF%B4%C3", "정하늘"),
            ("Jos%E9", "José"),
        ):
            with self.subTest(name=name):
                target = f"https://sample.test/Ann%20{raw}%20Kim"
                data, rel, detect = self.source(target, (f"Ann%20{raw}", f"{name} Kim"))
                result = docx.veil(data, self.store, detector=detect)
                masked = Document(BytesIO(result.data))
                self.assertRegex(
                    unquote(masked.part.rels[rel].target_ref),
                    r"^https://sample\.test/\[\[veilkit:[0-9a-f]+:\d+\]\]$",
                )
                self.assertIn(f"Ann {name} Kim", self.store._load(result.keyset_id).values())
                restored = docx.unveil(result.data, result.keyset_id, self.store)
                self.assertEqual(Document(BytesIO(restored)).part.rels[rel].target_ref, target)

    def test_ambiguous_overlap_is_rejected_before_saving(self):
        raw = "Ann%20%C8%AB%C3%B6"
        data, _, detect = self.source(f"https://sample.test/{raw}%20Kim", (raw, "홍철 Kim"))
        with (
            patch.object(self.store, "_save") as save,
            patch.object(self.store, "_save_record") as save_record,
            self.assertRaisesRegex(ValueError, "decode overlapping values unambiguously"),
        ):
            docx.veil(data, self.store, detector=detect)
        save.assert_not_called()
        save_record.assert_not_called()

    def test_unrepresentable_cuts_and_uninspectable_encodings_are_rejected(self):
        for target, value, reason in (
            ("https://sample.test/%41", "41", "part of a percent escape"),
            ("https://sample.test/%2541", "41", "part of a percent escape"),
            ("mailto:jane@xn--.test", "Jane", "invalid punycode label"),
            (
                "mailto:jane@xn--" + "a" * 60 + ".test",
                "Jane",
                "oversized punycode label",
            ),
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

    def test_match_ending_after_one_hex_digit_is_rejected(self):
        target = "https://sample.test/%41"
        start = target.index("%")

        def repeats(view):
            if view == target:
                yield start, start + 2

        with self.assertRaisesRegex(ValueError, "part of a percent escape"):
            _office_links.mask_target(target, "", "", repeats, self.fail, None)

    def test_restoration_rejects_out_of_order_edits(self):
        keyset = "a" * 32
        first, second = (quote(f"[[veilkit:{keyset}:{i}]]", safe="") for i in (1, 2))
        prefix = "https://sample.test/"
        target = prefix + first + "/" + second
        first_end = len(prefix) + len(first)
        edits = [(first_end + 1, len(target), "second"), (len(prefix), first_end, "first")]
        record = json.dumps(["part", "rId1", _office_links._digest(target), edits])
        from veilkit._keyset_store import KeysetEntry, KeysetRecord

        saved = KeysetRecord(
            keyset_id=keyset,
            entries=(KeysetEntry(ordinal=1, original=record, data_type="office_link"),),
        )
        restore = _office_links.restorer(keyset, saved)
        with self.assertRaisesRegex(ValueError, "Invalid external link restoration record"):
            restore(target, "part", "rId1")
