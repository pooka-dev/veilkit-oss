import json
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from veilkit import (
    PII_KINDS,
    DetectionPolicy,
    PiiMatch,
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
                policy = DetectionPolicy(**case["policy"])
                mode = case.get("mode", "pii")
                matches = detect(text, policy=policy, mode=mode)
                expected = [tuple(pair) for pair in case["expected"]]
                self.assertEqual(_values(text, matches), expected)
                self.assertLessEqual(
                    {kind for kind, _ in expected}, PII_KINDS | {"ALL"}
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
                policy = DetectionPolicy(
                    languages=["en"], word_level=level, numbers=True
                )
                self.assertEqual(
                    _values(text, detect(text, policy=policy)),
                    [*values, ("NUMBER", "42")],
                )
                self.assertEqual(analyze.called, level in ("medium", "high"))

    def test_unselected_noun_categories_skip_optional_analyzers(self):
        policy = DetectionPolicy(word_level="high", kinds=["EMAIL"])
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
        policy = DetectionPolicy(word_level="high", kinds=[])
        for text in ("", " \n42 and 안내\t", "Plain public content."):
            with (
                self.subTest(text=text),
                patch(
                    "veilkit._detection._detect_unit",
                    side_effect=AssertionError("unexpected detection"),
                ),
            ):
                expected = [PiiMatch(0, len(text), "ALL")] if text else []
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
        policy = DetectionPolicy(regions=["EU"])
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
            ({"kinds": ["NOT_A_KIND"]}, ValueError),
            ({"numbers": 1}, TypeError),
            ({"sensitive_fields": "true"}, TypeError),
        )
        for options, error in cases:
            with self.subTest(options=options), self.assertRaises(error):
                DetectionPolicy(**options)
        with self.assertRaisesRegex(TypeError, "DetectionPolicy"):
            detect("", policy={})
        with self.assertRaisesRegex(ValueError, "mode"):
            veil("", self.store, mode="invalid")

        regions = ["EU", "EU"]
        kinds = ["NAME"]
        policy = DetectionPolicy(regions=regions, kinds=kinds)
        regions.append("US")
        kinds.clear()
        self.assertEqual(policy.regions, ("EU",))
        self.assertEqual(policy.kinds, {"NAME"})
