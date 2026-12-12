import importlib.util
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from veilkit import Policy, PhoneMatcher, Match, SQLiteKeysetStore, detect, unveil, veil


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
            ("https://[", "fe80::cafe%25en0", "]:443", "IP"),
            ("Peer: ", "abcd::ef", "/64", "IP"),
            ("host:", "fe80::ab", "/64", "IP"),
            ("Peer: ", "2001:DB8:0000:0000:0000:0000:0000:00FF", ".", "IP"),
        )
        for pre, token, suffix, kind in positives:
            with self.subTest(token=token):
                self.assertEqual(detect(pre + token + suffix), [Match(len(pre), len(pre + token), kind)])

    def test_unrelated_and_invalid_tokens_are_untouched(self):
        values = (
            "08:24:20", "52:54:00:ff:fa:12:34:ab",
            "part :: separator", "fd00:::198.51.100.25", "2001:db8::1::f", "Qabcd::ef",
            "a@localhost", "a@-bad.example", "a@looks_good.example", "a@node..example",
            "a@another@bad.example", '"name here"@bad.example', "x" * 100_000 + "@example.org",
            "[" + ":" * 100_000 + "]", "name@" + "." * 100_000 + "example.org",
        )
        for text in values:
            with self.subTest(text=text[:55]):
                self.assertEqual(detect(text), [])

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "Install veilkit[encryption]")
    def test_mask_and_reopen_encrypted_store(self):
        key = bytes(range(32))
        source = "📬 Send to e\u0301lise@bücher.de via [::ffff:192.0.2.12]:443"
        result = veil(source, SQLiteKeysetStore(self.path, key=key))
        self.assertEqual(
            result.text, f"📬 Send to [[veilkit:{result.keyset_id}:1]] via [[[veilkit:{result.keyset_id}:2]]]:443"
        )
        self.assertEqual(unveil(result.text, result.keyset_id, SQLiteKeysetStore(self.path, key=key)), source)

    def test_custom_spans_validate_before_saving_and_merge_deterministically(self):
        value = "🙂 ACME and user@example.org"
        expected = [Match(2, 6, "NAME"), Match(11, len(value), "EMAIL")]
        spans = [Match(2, 6, "ORG"), Match(2, 6, "NAME"), Match(13, 17, "CONTACT")]
        self.assertEqual(detect(value, detector=lambda _: spans), expected)
        self.assertEqual(detect(value, detector=lambda _: reversed(spans)), expected)

        class RecordingStore:
            def _save(self, *_):
                raise AssertionError("Invalid input reached storage")

        invalid = (Match(False, 2, "NAME"), Match(-1, 1, "NAME"), Match(1, 50, "NAME"),
                   Match(2, 2, "NAME"), Match(7, 2, "NAME"), Match(1, 2, " "), (1, 2, "NAME"))
        for span in invalid:
            with self.subTest(span=span), self.assertRaises(ValueError):
                veil(value, RecordingStore(), detector=lambda _: [span])

    def test_policy_filters_internet_and_custom_matches(self):
        value = "user@example.org fe80::1%eth0 Private"
        supplied = Match(value.index("Private"), len(value), "NAME")
        policy = Policy(kinds=("IP",))
        address = value.index("fe80")
        self.assertEqual(
            detect(value, policy=policy, detector=lambda _: [supplied]),
            [Match(address, address + len("fe80::1%eth0"), "IP")],
        )
        self.assertEqual(detect(value, policy=Policy(kinds=("EMAIL",))), [Match(0, 16, "EMAIL")])

    def test_callback_receives_original_text_and_cannot_cross_existing_token(self):
        store = SQLiteKeysetStore(self.path, plaintext=True)
        prior = veil("user@example.org", store)
        text = prior.text + " private"
        calls = []

        def detector(unit):
            calls.append(unit)
            return [Match(0, len(prior.text), "NAME"), Match(len(prior.text) + 1, len(unit), "NAME")]

        second = veil(text, store, policy=Policy(), detector=detector)
        self.assertEqual(calls, [text])
        self.assertTrue(second.text.startswith(prior.text + " "))
        self.assertEqual(unveil(second.text, second.keyset_id, store), text)
        with self.assertRaisesRegex(ValueError, "crosses an existing"):
            veil(text, store, detector=lambda _: [Match(0, len(text), "NAME")])

    def test_iban_search_matches_a_scan_of_every_country_code(self):
        import random
        import re

        from veilkit._regions import _IBAN_BODIES, _IBAN_LENGTHS, _iban_matches

        start = re.compile(r"(?<!\w)([A-Z]{2})[0-9]{2}", re.ASCII | re.IGNORECASE)

        def scan(text):
            for match in start.finditer(text):
                length = _IBAN_LENGTHS.get(match[1].upper())
                body = length and _IBAN_BODIES[length].match(text, match.end())
                if not body:
                    continue
                value = re.sub(r"[- \t]", "", text[match.start() : body.end()]).upper()
                digits = "".join(
                    str(ord(char) - 55) if "A" <= char <= "Z" else char
                    for char in value[4:] + value[:4]
                )
                if int(digits) % 97 == 1:
                    yield match.start(), body.end(), "IBAN"

        pieces = (
            "DE89 3704 0044 0532 0130 00",
            "GB82WEST12345698765432",
            "fr76 3000 6000 0112 3456 7890 189",
            "xDE89",
            "_GB82",
            "12",
            " ",
            "-",
            "a",
            "Z",
            "9",
        )
        generator = random.Random(20261211)
        for _ in range(20_000):
            text = "".join(generator.choice(pieces) for _ in range(generator.randint(1, 6)))
            with self.subTest(text=text):
                self.assertEqual(list(_iban_matches(text)), list(scan(text)))

    @unittest.skipUnless(importlib.util.find_spec("phonenumbers"), "Install veilkit[phone]")
    def test_explicit_phone_region_and_extension(self):
        national = "☎ 020 7946 0958 x42."
        global_number = "+1 202-555-0123 ext. 45"
        self.assertEqual(detect(national), [])
        self.assertEqual(detect(national, detector=PhoneMatcher()), [])
        self.assertEqual(detect(national, detector=PhoneMatcher("US")), [])
        self.assertEqual(detect(national, detector=PhoneMatcher("GB")), [Match(2, len(national) - 1, "PHONE")])
        self.assertEqual(detect(global_number, detector=PhoneMatcher()), [Match(0, len(global_number), "PHONE")])
        self.assertEqual(
            detect("☎ (" + global_number + ").", detector=PhoneMatcher("GB")),
            [Match(3, 3 + len(global_number), "PHONE")],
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
            return [Match(2, len(text), "CONTACT")]

        store = SQLiteKeysetStore(self.path, plaintext=True)
        result = xlsx.veil(source.getvalue(), store, columns=(1, 1), detector=detector)
        self.assertEqual(calls, ["☎ 020 7946 0958 x42"])
        masked = load_workbook(BytesIO(result.data)).active
        self.assertEqual(masked["A1"].value, "field")
        self.assertEqual(masked["A2"].value, f"☎ [[veilkit:{result.keyset_id}:1]]")
        self.assertEqual(masked["B2"].value, "copy")
        restored = load_workbook(BytesIO(xlsx.unveil(result.data, result.keyset_id, store))).active
        self.assertEqual(restored["A2"].value, "☎ 020 7946 0958 x42")
