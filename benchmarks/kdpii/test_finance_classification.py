import unittest

from benchmarks.kdpii.finance_classification import experimental, frozen
from benchmarks.kdpii.finance_classification_benchmark import _DECOYS, differences


class FinanceClassificationTests(unittest.TestCase):
    def test_expands_recognized_institution_without_its_particle(self):
        expected = "672-008301-42-851 시티은행"
        text = f"{expected}인데요"
        matches = [(hit.kind, text[hit.start : hit.end]) for hit in experimental(text)]
        self.assertEqual(matches, [("ACCOUNT", expected)])

    def test_resolves_local_card_type_using_the_same_numeric_core(self):
        text = "계좌 확인 후. 카드번호: 90000000000000 농협"
        self.assertEqual([hit.kind for hit in frozen(text)], ["ACCOUNT"])
        matches = [(hit.kind, text[hit.start : hit.end]) for hit in experimental(text)]
        self.assertEqual(matches, [("CARD", "90000000000000")])

    def test_binds_card_issuer_product_and_network(self):
        expected = "하나은행 골드 VISA 카드 90000000000000"
        text = f"{expected}로 처리"
        matches = [(hit.kind, text[hit.start : hit.end]) for hit in experimental(text)]
        self.assertEqual(matches, [("CARD", expected)])

    def test_partial_run_stops_before_expiry(self):
        value = "1000 0000 0000 0000"
        text = f"카드번호: {value} 12/29"
        self.assertEqual(frozen(text), [])
        matches = [(hit.kind, text[hit.start : hit.end]) for hit in experimental(text)]
        self.assertEqual(matches, [("CARD", value)])

    def test_preserves_protected_ids_and_confusing_public_numbers(self):
        decoys = [
            *list(_DECOYS),
            "계좌: 기업은행 3333 333333 3333",
            "시티은행-010-1234-5678",
        ]
        for text in decoys:
            with self.subTest(text=text):
                self.assertEqual(experimental(text), frozen(text))
        report = differences(
            [(text, set(), {("PUBLIC", 0, len(text))}) for text in _DECOYS]
        )
        self.assertEqual(report["counts"]["new_public_overlaps"], 0)
        self.assertEqual(report["counts"]["non_finance_changed_cases"], 0)
