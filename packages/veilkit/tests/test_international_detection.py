import importlib.util
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from veilkit import DetectionPolicy, PhoneMatcher, PiiMatch, SQLiteKeysetStore, detect_pii, pseudonymize, restore


class InternationalDetectionTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "keysets.sqlite3"

    def test_original_code_point_spans(self):
        positives = (
            ("📬 «", "e\u0301lise@bu\u0308cher.de", "».", "EMAIL"),
            ("📬 ", "예시user@도메인.한국", ".", "EMAIL"),
            ("문의", "user@example.org", " 확인", "EMAIL"),
            ("원본은 ", "user@example.test", "에 보관", "EMAIL"),
            ("원본은 ", "user@bücher.de", "를 보관", "EMAIL"),
            ('"', "user@host.xn--p1ai", '".', "EMAIL"),
            ("[", "::", "]", "IP"),
            ("📬 https://[", "::ffff:192.0.2.12", "]:8080/status", "IP"),
            ("https://[", "fe80::cafe", "%25en0]:443", "IP"),
            ("Peer: ", "abcd::ef", "/64", "IP"),
            ("host:", "fe80::ab", "/64", "IP"),
            ("Peer: ", "2001:DB8:0000:0000:0000:0000:0000:00FF", ".", "IP"),
        )
        for pre, token, suffix, kind in positives:
            with self.subTest(token=token):
                self.assertEqual(detect_pii(pre + token + suffix), [PiiMatch(len(pre), len(pre + token), kind)])

    def test_unrelated_and_invalid_tokens_are_untouched(self):
        values = (
            "08:24:20", "52:54:00:12:34:ab", "52:54:00:ff:fa:12:34:ab",
            "part :: separator", "fd00:::198.51.100.25", "2001:db8::1::f", "Qabcd::ef",
            "a@localhost", "a@-bad.example", "a@looks_good.example", "a@node..example",
            "a@another@bad.example", '"name here"@bad.example', "x" * 100_000 + "@example.org",
            "[" + ":" * 100_000 + "]", "name@" + "." * 100_000 + "example.org",
        )
        for text in values:
            with self.subTest(text=text[:55]):
                self.assertEqual(detect_pii(text), [])

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "Install veilkit[encryption]")
    def test_mask_and_reopen_encrypted_store(self):
        key = bytes(range(32))
        source = "📬 Send to e\u0301lise@bücher.de via [::ffff:192.0.2.12]:443"
        result = pseudonymize(source, SQLiteKeysetStore(self.path, key=key))
        self.assertEqual(
            result.text, f"📬 Send to [[veilkit:{result.keyset_id}:1]] via [[[veilkit:{result.keyset_id}:2]]]:443"
        )
        self.assertEqual(restore(result.text, result.keyset_id, SQLiteKeysetStore(self.path, key=key)), source)

    def test_custom_spans_validate_before_saving_and_merge_deterministically(self):
        value = "🙂 ACME and user@example.org"
        expected = [PiiMatch(2, 6, "NAME"), PiiMatch(11, len(value), "EMAIL")]
        spans = [PiiMatch(2, 6, "ORG"), PiiMatch(2, 6, "NAME"), PiiMatch(13, 17, "CONTACT")]
        self.assertEqual(detect_pii(value, detector=lambda _: spans), expected)
        self.assertEqual(detect_pii(value, detector=lambda _: reversed(spans)), expected)

        class RecordingStore:
            def _save(self, *_):
                raise AssertionError("Invalid input reached storage")

        invalid = (PiiMatch(False, 2, "NAME"), PiiMatch(-1, 1, "NAME"), PiiMatch(1, 50, "NAME"),
                   PiiMatch(2, 2, "NAME"), PiiMatch(7, 2, "NAME"), PiiMatch(1, 2, " "), (1, 2, "NAME"))
        for span in invalid:
            with self.subTest(span=span), self.assertRaises(ValueError):
                pseudonymize(value, RecordingStore(), detector=lambda _: [span])

    def test_policy_filters_internet_and_custom_matches(self):
        value = "user@example.org fe80::1%eth0 Private"
        supplied = PiiMatch(value.index("Private"), len(value), "NAME")
        policy = DetectionPolicy(kinds=("IP",))
        address = value.index("fe80")
        self.assertEqual(
            detect_pii(value, policy=policy, detector=lambda _: [supplied]),
            [PiiMatch(address, address + len("fe80::1%eth0"), "IP")],
        )
        self.assertEqual(detect_pii(value, policy=DetectionPolicy(kinds=("EMAIL",))), [PiiMatch(0, 16, "EMAIL")])

    def test_callback_receives_original_text_and_cannot_cross_existing_token(self):
        store = SQLiteKeysetStore(self.path, plaintext=True)
        prior = pseudonymize("user@example.org", store)
        text = prior.text + " private"
        calls = []

        def detector(unit):
            calls.append(unit)
            return [PiiMatch(0, len(prior.text), "NAME"), PiiMatch(len(prior.text) + 1, len(unit), "NAME")]

        second = pseudonymize(text, store, policy=DetectionPolicy(), detector=detector)
        self.assertEqual(calls, [text])
        self.assertTrue(second.text.startswith(prior.text + " "))
        self.assertEqual(restore(second.text, second.keyset_id, store), text)
        with self.assertRaisesRegex(ValueError, "crosses an existing"):
            pseudonymize(text, store, detector=lambda _: [PiiMatch(0, len(text), "NAME")])

    @unittest.skipUnless(importlib.util.find_spec("phonenumbers"), "Install veilkit[phone]")
    def test_explicit_phone_region_and_extension(self):
        national = "☎ 020 7946 0958 x42."
        global_number = "+1 202-555-0123 ext. 45"
        self.assertEqual(detect_pii(national), [])
        self.assertEqual(detect_pii(national, detector=PhoneMatcher()), [])
        self.assertEqual(detect_pii(national, detector=PhoneMatcher("US")), [])
        self.assertEqual(detect_pii(national, detector=PhoneMatcher("GB")), [PiiMatch(2, len(national) - 1, "PHONE")])
        self.assertEqual(detect_pii(global_number, detector=PhoneMatcher()), [PiiMatch(0, len(global_number), "PHONE")])
        self.assertEqual(
            detect_pii("☎ (" + global_number + ").", detector=PhoneMatcher("GB")),
            [PiiMatch(3, 3 + len(global_number), "PHONE")],
        )
        for region in ("gb", "XX", ""):
            with self.subTest(region=region), self.assertRaises(ValueError):
                PhoneMatcher(region)

    @unittest.skipUnless(importlib.util.find_spec("openpyxl"), "Install veilkit[xlsx]")
    def test_xlsx_detector_respects_header_and_scope(self):
        from openpyxl import Workbook, load_workbook
        from veilkit import xlsx

        book = Workbook()
        book.active.append(["field", "public"])
        book.active.append(["☎ 020 7946 0958 x42", "copy"])
        source = BytesIO()
        book.save(source)
        calls = []

        def detector(text):
            calls.append(text)
            return [PiiMatch(2, len(text), "CONTACT")]

        store = SQLiteKeysetStore(self.path, plaintext=True)
        result = xlsx.pseudonymize(source.getvalue(), store, columns=(1, 1), detector=detector)
        self.assertEqual(calls, ["☎ 020 7946 0958 x42"])
        masked = load_workbook(BytesIO(result.data)).active
        self.assertEqual(masked["A1"].value, "field")
        self.assertEqual(masked["A2"].value, f"☎ [[veilkit:{result.keyset_id}:1]]")
        self.assertEqual(masked["B2"].value, "copy")
        restored = load_workbook(BytesIO(xlsx.restore(result.data, result.keyset_id, store))).active
        self.assertEqual(restored["A2"].value, "☎ 020 7946 0958 x42")
