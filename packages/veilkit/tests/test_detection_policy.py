import json
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from veilkit import (
    BUILTIN_KINDS,
    DictionaryMatcher,
    Policy,
    Match,
    SQLiteKeysetStore,
    detect,
    unveil,
    veil,
)

_FIXTURES = Path(__file__).with_name("fixtures") / "detection_policy.json"


def _values(text, matches):
    return [(match.kind, text[match.start : match.end]) for match in matches]


class DetectionPolicyTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.store = SQLiteKeysetStore(
            Path(directory) / "keysets.sqlite3", plaintext=True
        )

    def _require_language_models(self):
        if not (find_spec("kiwipiepy") and find_spec("nltk")):
            self.skipTest("Install Kiwi and NLTK")

        from nltk.data import find

        try:
            find("taggers/averaged_perceptron_tagger_eng/")
        except LookupError:
            self.skipTest("Provision the NLTK English POS model")

    def test_bilingual_fixture_spans_and_exact_round_trips(self):
        cases = json.loads(_FIXTURES.read_text(encoding="utf-8"))
        self.assertEqual(len({case["id"] for case in cases}), len(cases))
        for case in cases:
            with self.subTest(case=case["id"]):
                if case.get("requires_models"):
                    self._require_language_models()
                text = case["text"]
                policy = Policy(**case["policy"])
                mode = case.get("mode", "detect")
                matches = detect(text, policy=policy, mode=mode)
                expected = [tuple(pair) for pair in case["expected"]]
                self.assertEqual(_values(text, matches), expected)
                self.assertLessEqual(
                    {kind for kind, _ in expected}, BUILTIN_KINDS | {"ALL"}
                )

                result = veil(text, self.store, policy=policy, mode=mode)
                pieces = []
                originals = {}
                cursor = 0
                for match in matches:
                    self.assertLessEqual(cursor, match.start)
                    self.assertLess(match.start, match.end)
                    original = text[match.start : match.end]
                    ordinal = originals.setdefault(original, len(originals) + 1)
                    pieces.extend(
                        (
                            text[cursor : match.start],
                            f"[[veilkit:{result.keyset_id}:{ordinal}]]",
                        )
                    )
                    cursor = match.end
                pieces.append(text[cursor:])
                self.assertEqual(result.text, "".join(pieces))
                self.assertEqual(
                    unveil(result.text, result.keyset_id, self.store), text
                )

    def test_word_levels_expand_coverage_with_independent_number_control(self):
        text = "Dr. Avery Example reviews reports in London 42."
        tags = [
            (text.index(word), text.index(word) + len(word), tag)
            for word, tag in (
                ("Dr", "NNP"),
                ("Avery", "NNP"),
                ("Example", "NNP"),
                ("reviews", "VBZ"),
                ("reports", "NNS"),
                ("in", "IN"),
                ("London", "NNP"),
            )
        ]
        expected = {
            "none": [],
            "low": [("NAME", "Avery Example")],
            "medium": [
                ("PROPER_NOUN", "Dr"),
                ("NAME", "Avery Example"),
                ("PROPER_NOUN", "London"),
            ],
            "high": [
                ("PROPER_NOUN", "Dr"),
                ("NAME", "Avery Example"),
                ("NOUN", "reports"),
                ("PROPER_NOUN", "London"),
            ],
            "xhigh": [
                ("WORD", "Dr"),
                ("NAME", "Avery Example"),
                ("WORD", "reviews"),
                ("WORD", "reports"),
                ("WORD", "in"),
                ("WORD", "London"),
            ],
        }
        for level, values in expected.items():
            with (
                self.subTest(level=level),
                patch(
                    "veilkit._words._english_tags", return_value=iter(tags)
                ) as analyze,
            ):
                policy = Policy(
                    languages=["en"], word_level=level, numbers=True
                )
                self.assertEqual(
                    _values(text, detect(text, policy=policy)),
                    [*values, ("NUMBER", "42")],
                )
                self.assertEqual(analyze.called, level in ("medium", "high"))

    def test_unselected_noun_categories_skip_optional_analyzers(self):
        policy = Policy(word_level="high", kinds=["EMAIL"])
        text = "London 보고서 demo@example.test"
        with (
            patch(
                "veilkit._words._english_tags",
                side_effect=AssertionError("unexpected POS"),
            ),
            patch(
                "veilkit._words._tokenize_korean",
                side_effect=AssertionError("unexpected POS"),
            ),
        ):
            self.assertEqual(
                _values(text, detect(text, policy=policy)),
                [("EMAIL", "demo@example.test")],
            )

    def test_entire_text_mode_uses_one_token_and_bypasses_detectors(self):
        policy = Policy(word_level="high", kinds=[])
        for text in ("", " \n42 and 안내\t", "Plain public content."):
            with (
                self.subTest(text=text),
                patch(
                    "veilkit._detection._detect_unit",
                    side_effect=AssertionError("unexpected detection"),
                ),
            ):
                expected = [Match(0, len(text), "ALL")] if text else []
                self.assertEqual(detect(text, mode="all", policy=policy), expected)
                result = veil(text, self.store, mode="all", policy=policy)
                token = f"[[veilkit:{result.keyset_id}:1]]" if text else ""
                self.assertEqual(result.text, token)
                self.assertEqual(
                    unveil(result.text, result.keyset_id, self.store), text
                )

    def test_labeled_fields_keep_context_across_existing_tokens(self):
        initial = veil("demo@example.test", self.store)
        text = f"Name: Avery {initial.text} Example; Amount: 42"
        policy = Policy(regions=["EU"])
        self.assertEqual(
            _values(text, detect(text, policy=policy)),
            [("NAME", "Avery"), ("NAME", "Example")],
        )
        result = veil(text, self.store, policy=policy)
        self.assertIn(initial.text, result.text)
        self.assertIn("Amount: 42", result.text)
        self.assertEqual(unveil(result.text, result.keyset_id, self.store), text)

    def test_policy_validates_and_freezes_configuration(self):
        cases = (
            ({"regions": "EU"}, TypeError),
            ({"regions": ["ZZ"]}, ValueError),
            ({"languages": ["fr"]}, ValueError),
            ({"languages": [], "word_level": "low"}, ValueError),
            ({"word_level": "maximum"}, ValueError),
            ({"kinds": ["not-a-kind"]}, ValueError),
            ({"kinds": [""]}, ValueError),
            ({"kinds": ["1ID"]}, ValueError),
            ({"kinds": ["Ａ"]}, ValueError),
            ({"kinds": ["A" * 65]}, ValueError),
            ({"kinds": "EMAIL"}, TypeError),
            ({"kinds": [1]}, TypeError),
            ({"priority": "EMAIL"}, TypeError),
            ({"priority": ["email"]}, ValueError),
            ({"builtins": 0}, TypeError),
            ({"builtins": False, "numbers": True}, ValueError),
            ({"builtins": False, "word_level": "low"}, ValueError),
            ({"builtins": False, "korean_prose": True}, ValueError),
            ({"builtins": False, "korean_finance": True}, ValueError),
            ({"builtins": False, "sensitive_fields": True}, ValueError),
            ({"numbers": 1}, TypeError),
            ({"sensitive_fields": "true"}, TypeError),
        )
        for options, error in cases:
            with self.subTest(options=options), self.assertRaises(error):
                Policy(**options)
        with self.assertRaisesRegex(TypeError, "Policy"):
            detect("", policy={})
        with self.assertRaisesRegex(ValueError, "mode"):
            veil("", self.store, mode="invalid")

        regions = ["EU", "EU"]
        kinds = ["NAME"]
        priority = ["PROJECT_CODE", "EMAIL", "PROJECT_CODE"]
        policy = Policy(regions=regions, kinds=kinds, priority=priority)
        regions.append("US")
        kinds.clear()
        priority.clear()
        self.assertEqual(policy.regions, ("EU",))
        self.assertEqual(policy.kinds, {"NAME"})
        self.assertEqual(policy.priority, ("PROJECT_CODE", "EMAIL"))
        self.assertTrue(policy.builtins)
        self.assertEqual(
            policy,
            Policy(regions=("EU",), kinds={"NAME"}, priority=("PROJECT_CODE", "EMAIL")),
        )

    def test_custom_kinds_select_detector_output(self):
        text = "Mail a@example.com about PRJ-0042"

        def employees(value):
            start = value.index("PRJ-")
            return [Match(start, start + 8, "PROJECT_CODE"), Match(0, 4, "OTHER")]

        self.assertNotIn("PROJECT_CODE", BUILTIN_KINDS)
        self.assertNotIn("LOGIN", BUILTIN_KINDS)
        policy = Policy(kinds=("PROJECT_CODE",))
        self.assertEqual(
            _values(text, detect(text, policy=policy, detector=employees)),
            [("PROJECT_CODE", "PRJ-0042")],
        )
        mixed = Policy(kinds=("EMAIL", "PROJECT_CODE"))
        self.assertEqual(
            _values(text, detect(text, policy=mixed, detector=employees)),
            [("EMAIL", "a@example.com"), ("PROJECT_CODE", "PRJ-0042")],
        )
        self.assertEqual(detect(text, policy=Policy(kinds=("PROJECT_CODE",))), [])

        def login(value):
            return [Match(5, 18, "LOGIN")]

        self.assertEqual(
            _values(text, detect(text, policy=Policy(kinds=("LOGIN",)), detector=login)),
            [("LOGIN", "a@example.com")],
        )

    def test_builtins_off_runs_only_caller_matchers(self):
        text = "a@example.com 010-1234-5678 Project Falcon PRJ-0042"

        def employees(value):
            start = value.index("PRJ-")
            return [Match(start, start + 8, "PROJECT_CODE")]

        policy = Policy(builtins=False)
        self.assertEqual(detect(text, policy=policy), [])
        self.assertEqual(
            _values(text, detect(text, policy=policy, detector=employees)),
            [("PROJECT_CODE", "PRJ-0042")],
        )
        for options in ({"numbers": True}, {"nouns": True}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "builtins"):
                detect(text, policy=policy, **options)

        veiled = veil(text, self.store, policy=policy, detector=employees)
        self.assertIn("a@example.com", veiled.text)
        self.assertNotIn("PRJ-0042", veiled.text)
        self.assertEqual(unveil(veiled.text, veiled.keyset_id, self.store), text)

    @unittest.skipUnless(find_spec("ahocorasick"), "dictionary extra is not installed")
    def test_builtins_off_keeps_dictionary_terms(self):
        text = "a@example.com Project Falcon PRJ-0042"

        def employees(value):
            start = value.index("PRJ-")
            return [Match(start, start + 8, "PROJECT_CODE")]

        dictionary = DictionaryMatcher(["Project Falcon"])
        self.assertEqual(
            _values(
                text,
                detect(
                    text,
                    policy=Policy(builtins=False),
                    dictionary=dictionary,
                    detector=employees,
                ),
            ),
            [("DICTIONARY", "Project Falcon"), ("PROJECT_CODE", "PRJ-0042")],
        )
        self.assertEqual(
            detect(
                text,
                policy=Policy(builtins=False, kinds=("PROJECT_CODE",)),
                dictionary=dictionary,
            ),
            [],
        )

    def test_digit_free_inputs_keep_mac_and_full_width_fields(self):
        cases = (
            (
                "nic de:ad:be:ef:ca:fe or AA-BB-CC-DD-EE-FF, not AA:BB:CC:DD:EE:FF:AA",
                [("MAC", "de:ad:be:ef:ca:fe"), ("MAC", "AA-BB-CC-DD-EE-FF")],
            ),
            ("Name：Alex Kim", [("NAME", "Alex Kim")]),
            ("name＝Alex Kim", [("NAME", "Alex Kim")]),
            ("Alex Kim, no labels here", []),
        )
        for regions in (("KR",), ("KR", "EU", "US", "UK", "CA", "AU")):
            for text, expected in cases:
                with self.subTest(regions=regions, text=text):
                    self.assertEqual(
                        _values(text, detect(text, policy=Policy(regions=regions))),
                        expected,
                    )

    def test_priority_decides_kind_for_overlapping_spans(self):
        text = "id a@example.com"

        def whole_id(value):
            return [Match(3, len(value), "LOGIN")]

        self.assertEqual(
            detect(text, policy=Policy(), detector=whole_id),
            [Match(3, 16, "EMAIL")],
        )
        self.assertEqual(
            detect(text, policy=Policy(priority=("LOGIN",)), detector=whole_id),
            [Match(3, 16, "LOGIN")],
        )
        self.assertEqual(
            detect(
                text,
                policy=Policy(priority=("EMAIL", "LOGIN")),
                detector=whole_id,
            ),
            [Match(3, 16, "EMAIL")],
        )


class RegionPackTests(unittest.TestCase):
    SAMPLE = (
        "주민 900101-1234567; 010-1234-5678; 사업자 220-81-62517; "
        "a@example.org; 52:54:00:12:34:ab; fe80::1%eth0 up; "
        "IBAN FR76 3000 6000 0112 3456 7890 189; +44 20 7946 0958; "
        "account 1234567890; SSN: 123-45-6789"
    )

    def test_default_policy_applies_only_universal_rules(self):
        text = self.SAMPLE
        expected = [
            ("EMAIL", "a@example.org"),
            ("MAC", "52:54:00:12:34:ab"),
            ("IP", "fe80::1%eth0"),
            ("IBAN", "FR76 3000 6000 0112 3456 7890 189"),
            ("PHONE", "+44 20 7946 0958"),
            ("ACCOUNT", "1234567890"),
            ("US_SSN", "123-45-6789"),
        ]
        for policy in (None, Policy(), Policy.universal()):
            with self.subTest(policy=policy):
                self.assertEqual(_values(text, detect(text, policy=policy)), expected)
        self.assertEqual(Policy(), Policy.universal())
        self.assertEqual(Policy().regions, ())

    def test_kr_preset_adds_korean_identifiers(self):
        text = self.SAMPLE
        found = _values(text, detect(text, policy=Policy.kr()))
        for value in (
            ("RRN", "900101-1234567"),
            ("PHONE", "010-1234-5678"),
            ("BIZNO", "220-81-62517"),
            ("EMAIL", "a@example.org"),
        ):
            self.assertIn(value, found)

    def test_presets_name_regions_and_pass_options(self):
        self.assertEqual(Policy.kr().regions, ("KR",))
        self.assertEqual(Policy.us().regions, ("US",))
        self.assertEqual(Policy.uk().regions, ("UK",))
        self.assertEqual(Policy.eu().regions, ("EU",))
        self.assertEqual(Policy.ca().regions, ("CA",))
        self.assertEqual(Policy.au().regions, ("AU",))
        self.assertEqual(Policy.for_regions("KR", "US").regions, ("KR", "US"))
        self.assertEqual(Policy.for_regions(), Policy.universal())
        self.assertTrue(Policy.kr(korean_prose=True).korean_prose)
        self.assertEqual(Policy.us(kinds=("ACCOUNT",)).kinds, frozenset({"ACCOUNT"}))
        with self.assertRaises(TypeError):
            Policy.universal(regions=("KR",))
        with self.assertRaises(TypeError):
            Policy.kr(regions=("US",))
        with self.assertRaisesRegex(ValueError, "unsupported"):
            Policy.for_regions("JP")
        for options in ({"korean_prose": True}, {"korean_finance": True}):
            with self.subTest(options=options):
                with self.assertRaisesRegex(ValueError, "KR region"):
                    Policy.us(**options)

    def test_labels_and_attached_institutions_outrank_context_free_formats(self):
        both = Policy.for_regions("KR", "US")
        every = Policy.for_regions("KR", "US", "UK", "EU", "CA", "AU")
        for text, policy, expected in (
            ("계좌 123-45-6789", both, ("ACCOUNT", "123-45-6789")),
            ("사번: 123-45-6789", both, ("EMPLOYEE_ID", "123-45-6789")),
            ("농협 302-555-0134", both, ("ACCOUNT", "농협 302-555-0134")),
            ("국민은행 021-2345-6789", every, ("ACCOUNT", "국민은행 021-2345-6789")),
            (
                "Bank of America 000-00-00000",
                both,
                ("ACCOUNT", "Bank of America 000-00-00000"),
            ),
            (
                "Bank of America 900101-1234567",
                both,
                ("ACCOUNT", "Bank of America 900101-1234567"),
            ),
            ("Bank of America 202-555-0134", Policy.us(), ("PHONE", "202-555-0134")),
            ("주문번호 123-45-6789", both, ("US_SSN", "123-45-6789")),
        ):
            with self.subTest(text=text):
                self.assertEqual(_values(text, detect(text, policy=policy)), [expected])

    def test_account_cues_apply_everywhere_and_short_names_stay_weak(self):
        for text in ("Please send to account 1234567890", "Acct: 1234567890"):
            for policy in (None, Policy.us()):
                with self.subTest(text=text, policy=policy):
                    self.assertEqual(
                        _values(text, detect(text, policy=policy)),
                        [("ACCOUNT", "1234567890")],
                    )
        for text in (
            "I am 1234567890",
            "Section A-B 1234567890",
            "P.S. 1234567890",
            "All in 1234567890",
        ):
            with self.subTest(text=text):
                self.assertEqual(detect(text, policy=Policy.us()), [])
        for text in ("Capital One 1234567890", "Wells Fargo Bank 1234567890"):
            with self.subTest(text=text):
                self.assertEqual(
                    _values(text, detect(text, policy=Policy.us())),
                    [("ACCOUNT", text)],
                )

    def test_international_numbers_need_a_country_code_and_stop_before_decimals(self):
        for text, expected in (
            ("Call +82 10-1234-5678 today", ["+82 10-1234-5678"]),
            ("Call +1 (202) 555-0134 now", ["+1 (202) 555-0134"]),
            ("Fax +1.202.555.0134.", ["+1.202.555.0134"]),
            ("Price +33 1 99 00 00 00 42.50", ["+33 1 99 00 00 00"]),
            ("Price +33 1 99 00 00 00 42,50", ["+33 1 99 00 00 00"]),
            ("Avery,+44 20 7946 0958,42", ["+44 20 7946 0958"]),
            ("Call +1 202 555 0134 12345", ["+1 202 555 0134"]),
            ("Since +44 20 7946 0958 2024-01-15", ["+44 20 7946 0958"]),
            ("Score +100 200", []),
            ("Offset +09:00", []),
            ("Range +1234567890123456", []),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    [text[m.start : m.end] for m in detect(text)], expected
                )
        # A selected region delimits its own numbers.
        text = "Test +353 1 234 5678 42."
        self.assertEqual(
            _values(text, detect(text, policy=Policy.eu())),
            [("PHONE", "+353 1 234 5678")],
        )
        self.assertEqual(
            _values(text, detect(text)), [("PHONE", "+353 1 234 5678 42")]
        )
        # The KR rule delimits the +82 70 numbers it accepts. The universal rule
        # still covers the ones it rejects and other countries' numbers.
        for text, expected in (
            ("Call +82 70 1234 5678 42", ["+82 70 1234 5678"]),
            ("Tel. +82 70 1234 5678", ["+82 70 1234 5678"]),
            ("주문번호 +82 70 1234 5678", ["+82 70 1234 5678"]),
            (
                "Seoul +82 2 1234 5678, Berlin +49 1512-3456789",
                ["+82 2 1234 5678", "+49 1512-3456789"],
            ),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    [text[m.start : m.end] for m in detect(text, policy=Policy.kr())],
                    expected,
                )

    def test_region_packs_cover_every_universal_value(self):
        presets = (
            None,
            Policy.kr(),
            Policy.us(),
            Policy.uk(),
            Policy.eu(),
            Policy.ca(),
            Policy.au(),
            Policy.for_regions("KR", "US", "UK", "EU", "CA", "AU"),
        )
        for text, values in (
            ("+39 02 1234 5678", ["+39 02 1234 5678"]),
            ("+39 312 345 6789", ["+39 312 345 6789"]),
            ("+86 010 1234 5678", ["+86 010 1234 5678"]),
            ("Account manager +82-70-1234-5678", ["+82-70-1234-5678"]),
            ("Tel. +82 70 1234 5678", ["+82 70 1234 5678"]),
            ("주민등록번호: 900101-1234567 확인", ["900101-1234567"]),
            ("SSN: 123-45-6789 (primary)", ["123-45-6789"]),
            ("Acct: 302-555-0134", ["302-555-0134"]),
            ("IBAN GB82 WEST 1234 5698 7654 32", ["GB82 WEST 1234 5698 7654 32"]),
        ):
            for policy in presets:
                with self.subTest(text=text, policy=policy):
                    covered = set()
                    for match in detect(text, policy=policy):
                        covered.update(range(match.start, match.end))
                    for value in values:
                        start = text.index(value)
                        self.assertLessEqual(
                            set(range(start, start + len(value))), covered
                        )
        def inner(value):
            start = value.index("1234")
            return [Match(start, start + 4, "PROJECT_CODE")]

        # A custom match inside a KR number merges with the whole number.
        for text, value in (
            ("Tel +82 70 1234 5678", "+82 70 1234 5678"),
            ("Tel 070 1234 5678", "070 1234 5678"),
            ("대표 1588-1234 문의", "1588-1234"),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    _values(text, detect(text, policy=Policy.kr(), detector=inner)),
                    [("PHONE", value)],
                )

    def test_cards_keep_their_kind_only_outside_stronger_kinds(self):
        kr_us = Policy.for_regions("KR", "US")
        for text, policy, expected in (
            ("9001011234563", Policy.kr(), ("RRN", "9001011234563")),
            ("신한카드 9001011234563", Policy.kr(), ("RRN", "신한카드 9001011234563")),
            ("IBAN DK5000400440116243", None, ("IBAN", "DK5000400440116243")),
            ("4111111111111111@example.com", None, ("EMAIL", "4111111111111111@example.com")),
            (
                "4111 1111 1111 1111@example.com",
                None,
                ("EMAIL", "4111 1111 1111 1111@example.com"),
            ),
            ("토스뱅크 9436-8199-7787-2074", Policy.kr(), ("CARD", "토스뱅크 9436-8199-7787-2074")),
            ("Account number: 4111 1111 1111 1111", None, ("CARD", "4111 1111 1111 1111")),
            # The checksum must not decide whether the bank name is masked.
            ("Capital One 9001011234563", kr_us, ("ACCOUNT", "Capital One 9001011234563")),
            ("Capital One 9001011234564", kr_us, ("ACCOUNT", "Capital One 9001011234564")),
            # A label or attached account decides when a card gives way.
            ("Account number: 9001011234563", Policy.kr(), ("ACCOUNT", "9001011234563")),
            ("국민은행 9001011234563", Policy.kr(), ("ACCOUNT", "국민은행 9001011234563")),
            ("입금 신한 9001011234563", Policy.kr(), ("ACCOUNT", "신한 9001011234563")),
            # A second card candidate in the same group gives way too.
            (
                "4242 4242 4242 4242 4242@example.com",
                None,
                ("EMAIL", "4242 4242 4242 4242 4242@example.com"),
            ),
            # A form-label value runs to the record end and decides for the group.
            (
                "Account number: 4111 1111 1111 1111, jane@example.com",
                None,
                ("ACCOUNT", "4111 1111 1111 1111, jane@example.com"),
            ),
            ("9001011234563", Policy.kr(priority=("CARD",)), ("CARD", "9001011234563")),
            ("9001011234563", Policy.kr(priority=("EMAIL",)), ("RRN", "9001011234563")),
        ):
            with self.subTest(text=text):
                self.assertEqual(_values(text, detect(text, policy=policy)), [expected])
        # A NUMBER added after the first check can join a card to an RRN.
        text = "4111111111111111.900101-1234567"
        for policy in (Policy.kr(), Policy.for_regions("KR", "US")):
            with self.subTest(regions=policy.regions):
                self.assertEqual(
                    _values(text, detect(text, numbers=True, policy=policy)),
                    [("RRN", text)],
                )

    def test_non_geographic_phones_merge_partial_overlaps(self):
        from veilkit._detection import _non_geographic_phones

        text = "Tel 070 1234 5678"
        number = Match(4, 17, "PHONE")
        for existing, expected in (
            ([Match(0, 6, "PROJECT_CODE")], [number]),
            ([Match(0, 4, "PROJECT_CODE")], [number]),
            ([Match(4, 17, "PROJECT_CODE")], []),
            ([Match(0, 20, "PROJECT_CODE")], []),
            ([Match(4, 8, "PROJECT_CODE")], [number]),
            ([Match(4, 17, "NUMBER")], [number]),
        ):
            with self.subTest(existing=existing):
                self.assertEqual(list(_non_geographic_phones(text, existing)), expected)

    def test_labeled_national_ids_apply_in_every_policy(self):
        for text, expected in (
            ("주민등록번호: 900101-1234567", ("RRN", "900101-1234567")),
            ("주민번호=9001011234567", ("RRN", "9001011234567")),
            ("Resident registration number: 900101-1234567", ("RRN", "900101-1234567")),
            ("주민등록번호: 900101-1234567 확인 부탁드립니다.", ("RRN", "900101-1234567")),
            ("주민번호: 900101-1234567입니다", ("RRN", "900101-1234567")),
            ("사업자등록번호: 123-45-67891", ("BIZNO", "123-45-67891")),
            ("SSN: 123-45-6789 (primary)", ("US_SSN", "123-45-6789")),
            ("SSN: 123-45-6789/DOB 01/02/1990", ("US_SSN", "123-45-6789")),
            ("NINO: AB 12 34 56 C (verified)", ("UK_NINO", "AB 12 34 56 C")),
            ("DNI: 12345678Z, gracias", ("ES_DNI", "12345678Z")),
            ("PPSN: 1234567T today", ("IE_PPSN", "1234567T")),
        ):
            for policy in (None, Policy.us(), Policy.kr()):
                with self.subTest(text=text, policy=policy):
                    self.assertEqual(_values(text, detect(text, policy=policy)), [expected])
        for text in (
            "주민등록번호: 901301-1234567",
            "연락처 900101-1234567",
            "사업자등록번호: 123-45-67890",
            "SSN: 123-45-6789-12",
            "SSN: 123-45-67890",
            "PPSN: 1234567 in review",
        ):
            with self.subTest(text=text):
                self.assertEqual(detect(text), [])

    def test_korean_mailbox_labels_need_the_korean_language(self):
        text = "문의user@example.org"
        self.assertEqual(_values(text, detect(text)), [("EMAIL", "user@example.org")])
        self.assertEqual(
            _values(text, detect(text, policy=Policy(languages=("en",)))),
            [("EMAIL", text)],
        )

    def test_packaged_english_lexicon_matches_the_collector_rule(self):
        script = (
            Path(__file__).resolve().parents[3]
            / "scripts"
            / "lexicons"
            / "collect_en_banks.py"
        )
        if not script.exists():
            self.skipTest("Requires a source checkout")
        from importlib.util import module_from_spec, spec_from_file_location
        from importlib.resources import files
        import csv

        spec = spec_from_file_location("collect_en_banks", script)
        collector = module_from_spec(spec)
        spec.loader.exec_module(collector)
        data = files("veilkit._lexicons").joinpath("en_financial.tsv")
        with data.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle, delimiter="\t"))
        mismatched = [
            row["term"]
            for row in rows
            if row["strength"]
            != collector.strength(row["category"], row["term"], row["source_id"])
        ]
        self.assertEqual(mismatched, [])
        strong = {row["term"] for row in rows if row["strength"] == "strong"}
        self.assertFalse({"i am", "a b", "p s", "all in"} & strong)

    def test_field_label_cache_cap_preserves_matches_past_limit(self):
        from unittest.mock import patch
        from veilkit import _fields
        from veilkit._fields import _LABEL_CACHE_SIZE, field_matches

        cached_prefix = "Email: pre@example.com"
        unknown = "\n".join(
            f"custom_key_{i}: value_{i}" for i in range(_LABEL_CACHE_SIZE)
        )
        tail = "\n".join(
            [
                'extra_quoted_key: "Email: ignored@example.com"',
                "Email: first@example.com",
                "  email : second@example.com",
                "Name: Jane Doe",
                "  NAME  : John Roe",
                "SSN: 123-45-6789 (primary)",
                'Name: "Quoted Name"',
                "Email: third@example.com",
            ]
        )
        text = cached_prefix + "\n" + unknown + "\n" + tail
        offset = len(cached_prefix) + 1 + len(unknown) + 1
        with patch("veilkit._fields._field_kind", wraps=_fields._field_kind) as lookup:
            all_hits = [
                (start, end, kind, text[start:end])
                for start, end, kind in field_matches(text, ("en", "ko"), False, None)
            ]
            # 1 ("Email") + (_LABEL_CACHE_SIZE - 1) fill the cache; the last unknown
            # key and all non-"Email" tail labels miss the cache (including repeated
            # "Name"), while "Email" cached before the cap is reused on both repeats.
            self.assertEqual(lookup.call_count, 1 + _LABEL_CACHE_SIZE + 6)
        with patch("veilkit._fields._field_kind", wraps=_fields._field_kind) as lookup:
            expected = [
                (start, end, kind, tail[start:end])
                for start, end, kind in field_matches(tail, ("en", "ko"), False, None)
            ]
            # Below the cap, both repeated "Email" and repeated "Name" hit the cache.
            self.assertEqual(lookup.call_count, 6)
        actual = [
            (start - offset, end - offset, kind, value)
            for start, end, kind, value in all_hits
            if start >= offset
        ]
        self.assertEqual(actual, expected)
        self.assertEqual(all_hits[0][2:], ("EMAIL", "pre@example.com"))
        self.assertEqual(
            [(kind, value) for _, _, kind, value in actual],
            [
                ("EMAIL", "first@example.com"),
                ("EMAIL", "second@example.com"),
                ("NAME", "Jane Doe"),
                ("NAME", "John Roe"),
                ("US_SSN", "123-45-6789"),
                ("NAME", "Quoted Name"),
                ("EMAIL", "third@example.com"),
            ],
        )
        self.assertEqual(
            _values(text, detect(text)),
            [("EMAIL", "pre@example.com"), *_values(tail, detect(tail))],
        )
