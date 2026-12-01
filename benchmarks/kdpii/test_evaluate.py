"""Synthetic tests for the KDPII scoring and privacy boundaries."""

import unittest
from collections import Counter

from evaluate import Gold, _pairs, dialogue_split, score, wilson
from veilkit import PiiMatch


class ScoringTest(unittest.TestCase):
    def test_exact_and_core_use_the_same_category(self):
        text = "농협 123-456-789"
        gold = [Gold(0, len(text), "QT_ACCOUNT_NUMBER")]
        predicted = [PiiMatch(3, len(text), "ACCOUNT")]
        self.assertEqual(_pairs(text, gold, predicted, "exact"), set())
        self.assertEqual(_pairs(text, gold, predicted, "core"), {0})
        self.assertEqual(_pairs(text, gold, predicted, "overlap"), {0})
        self.assertEqual(
            _pairs(text, gold, [PiiMatch(3, 10, "CARD")], "overlap"), set()
        )

    def test_overlap_uses_each_prediction_at_most_once_and_finds_both_matches(self):
        gold = [Gold(0, 6, "QT_PHONE"), Gold(5, 10, "QT_MOBILE")]
        predictions = [PiiMatch(3, 7, "PHONE"), PiiMatch(0, 2, "PHONE")]
        self.assertEqual(len(_pairs("x" * 10, gold, predictions[:1], "overlap")), 1)
        self.assertEqual(_pairs("x" * 10, gold, predictions, "overlap"), {0, 1})

    def test_invalid_offsets_do_not_turn_annotated_sentences_into_negatives(self):
        rows = [
            {
                "sentence": [
                    {
                        "id": "Synthetic.1.1",
                        "form": "예제",
                        "PNE": [
                            {"label": "PS_NAME", "begin": 0, "end": 1, "form": "불일치"}
                        ],
                    },
                    {"id": "Synthetic.1.2", "form": "합성", "PNE": []},
                ]
            }
        ]

        def synthetic_detector(_):
            return [PiiMatch(0, 1, "NAME")]

        result = score(rows, {"synthetic": synthetic_detector}, "all")
        self.assertEqual(result["excluded_spans"], 1)
        self.assertEqual(result["negative_sentences"], 1)
        self.assertEqual(
            result["engines"]["synthetic"]["false_positives_per_1000"], 1000
        )
        self.assertNotIn("예제", repr(result))

    def test_financial_precision_counts_unmatched_predictions(self):
        rows = [
            {
                "sentence": [
                    {
                        "id": "Synthetic.2.1",
                        "form": "111-11-111111",
                        "PNE": [
                            {
                                "label": "QT_ACCOUNT_NUMBER",
                                "begin": 0,
                                "end": 13,
                                "form": "111-11-111111",
                            }
                        ],
                    },
                    {"id": "Synthetic.2.2", "form": "222-22-222222", "PNE": []},
                ]
            }
        ]
        result = score(
            rows,
            {"synthetic": lambda text: [PiiMatch(0, len(text), "ACCOUNT")]},
            "all",
        )
        metrics = result["labels"]["QT_ACCOUNT_NUMBER"]["metrics"]["synthetic"]
        self.assertEqual(metrics["exact"]["recall"], 1)
        self.assertEqual(metrics["predicted_spans"], 2)
        self.assertEqual(metrics["exact_precision"], 0.5)

    def test_split_is_independent_of_order_and_intervals_handle_extremes(self):
        keys = [f"Synthetic.{i}" for i in range(100)]
        self.assertEqual(
            {k: dialogue_split(k) for k in keys},
            {k: dialogue_split(k) for k in reversed(keys)},
        )
        self.assertEqual(set(Counter(map(dialogue_split, keys))), {"dev", "test"})
        self.assertIsNone(wilson(0, 0))
        self.assertEqual(wilson(0, 100)[0], 0)
        self.assertEqual(wilson(100, 100)[1], 1)
