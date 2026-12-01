import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook, load_workbook
from veilkit import SQLiteKeysetStore, unveil, veil
from veilkit.documents import xlsx

from benchmarks.kdpii.finance_v2_boundaries import (
    BoundaryDetector,
    BoundaryLexicon,
    BoundaryTrial,
    boundary_trials,
    frozen_v2191,
)
from benchmarks.kdpii.finance_v2_loop import _POLICY
from benchmarks.kdpii.finance_v2_refine import Trial

_ACCOUNT_BODY = "119-77-123456"
_CARD_BODY = "4000 0000 0000 0000"
_ACCOUNT = f"{_ACCOUNT_BODY} 국민"
_CARD = f"KB국민은행마스터비자 {_CARD_BODY}"
_ACCOUNT_TEXT = f"여기로 송금할게요. {_ACCOUNT}인가?"
_CARD_TEXT = f"카드번호는 {_CARD}로 결제할게요."


class FinanceBoundaryTests(unittest.TestCase):
    def setUp(self):
        shapes = {(4, 4, 4, 4): {"CARD": 12}, (3, 2, 6): {"ACCOUNT": 8}}
        self.reference = frozen_v2191((shapes, {}))
        self.detector = BoundaryDetector(
            BoundaryTrial(card=9, account=4, rescue=3),
            self.reference,
            BoundaryLexicon({}),
        )

    def test_frozen_recipe_and_200_new_candidates(self):
        self.assertEqual(self.reference.trial, Trial(7, 4, 3))
        schedule = boundary_trials()
        self.assertEqual(len(schedule), 200)
        self.assertEqual(len(set(schedule)), 200)
        self.assertEqual(len({trial.focus for trial in schedule}), 200)
        self.assertEqual(schedule[180], self.detector.trial)

    def test_new_boundaries_round_trip_through_public_text_and_xlsx_apis(self):
        for text, body in ((_ACCOUNT_TEXT, _ACCOUNT_BODY), (_CARD_TEXT, _CARD_BODY)):
            (match,) = self.reference(text)
            self.assertEqual(text[match.start : match.end], body)
        resource = Workbook()
        self.addCleanup(resource.close)
        sheet = resource.active
        sheet.title = "Example"
        sheet["B2"] = _ACCOUNT_TEXT
        sheet["B3"] = _CARD_TEXT
        sheet["C2"] = "범위 밖"
        buffer = BytesIO()
        resource.save(buffer)
        scope = {"sheet": "Example", "rows": (2, 3), "columns": (2, 2)}
        source = buffer.getvalue()
        start_account = _ACCOUNT_TEXT.index(_ACCOUNT)
        start_card = _CARD_TEXT.index(_CARD)
        with TemporaryDirectory() as directory:
            store = SQLiteKeysetStore(
                Path(directory) / "keysets.sqlite", key=b"\x22" * 32
            )
            plain = f"{_ACCOUNT_TEXT}\n{_CARD_TEXT}"
            hidden = veil(plain, store, detector=self.detector, policy=_POLICY)
            for value in (_ACCOUNT_BODY, "국민", _CARD_BODY, "마스터비자"):
                self.assertNotIn(value, hidden.text)
            self.assertIn("인가?", hidden.text)
            self.assertIn("로 결제할게요.", hidden.text)
            self.assertEqual(unveil(hidden.text, hidden.keyset_id, store), plain)

            preview = xlsx.preview(
                source, detector=self.detector, policy=_POLICY, **scope
            )
            self.assertEqual(
                [(m.unit, m.kind, m.start, m.end) for m in preview],
                [
                    ("B2", "ACCOUNT", start_account, start_account + len(_ACCOUNT)),
                    ("B3", "CARD", start_card, start_card + len(_CARD)),
                ],
            )
            result = xlsx.veil(
                source, store, detector=self.detector, policy=_POLICY, **scope
            )
            hidden_book = load_workbook(BytesIO(result.data))
            self.addCleanup(hidden_book.close)
            concealed = hidden_book.active
            self.assertNotIn(_ACCOUNT_BODY, concealed["B2"].value)
            self.assertNotIn("국민", concealed["B2"].value)
            self.assertNotIn(_CARD_BODY, concealed["B3"].value)
            self.assertNotIn("마스터비자", concealed["B3"].value)
            self.assertEqual(concealed["C2"].value, "범위 밖")
            reopened = load_workbook(
                BytesIO(xlsx.unveil(result.data, result.keyset_id, store))
            )
            self.addCleanup(reopened.close)
            self.assertEqual(reopened.active["B2"].value, _ACCOUNT_TEXT)
            self.assertEqual(reopened.active["B3"].value, _CARD_TEXT)

    def test_no_boundary_can_cross_an_existing_token(self):
        token = "[[veilkit:0123456789abcdef0123456789abcdef:1]]"
        for text in (
            f"송금 {_ACCOUNT_BODY} {token} 국민인가?",
            f"KB국민은행마스터비자 {token} {_CARD_BODY}로 결제.",
        ):
            start = text.index(token)
            end = start + len(token)
            self.assertTrue(
                all(hit.end <= start or hit.start >= end for hit in self.detector(text))
            )
