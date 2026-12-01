import json
import unittest
from contextlib import redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import Workbook, load_workbook
from veilkit import SQLiteKeysetStore, unveil, veil
from veilkit.documents import xlsx

from benchmarks.kdpii import finance_v2_trials as runner
from benchmarks.kdpii.finance_v2_loop import _POLICY
from benchmarks.kdpii.finance_v2_refine import RefinedDetector, trials


class FinanceV2ContinuationTests(unittest.TestCase):
    def setUp(self):
        shapes = {(4, 2, 7): {"ACCOUNT": 5}, (4, 4, 4, 4): {"CARD": 7}}
        self.detector = RefinedDetector(trials()[0], shapes, {})

    def test_refined_boundaries_round_trip_in_text_and_xlsx(self):
        account = "1111 22 3333333 카카오뱅크"
        card = "블랙 4000 0000 0000 0000"
        account_text = f"만약 필요하다면 {account}로 입금해 주세요."
        card_text = f"카드번호는 {card}에요."
        source_text = f"{account_text}\n{card_text}"
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = SQLiteKeysetStore(
            Path(directory.name) / "keysets.sqlite", key=b"\x12" * 32
        )
        resource = Workbook()
        self.addCleanup(resource.close)
        sheet = resource.active
        sheet.title = "Fixture"
        sheet["B2"] = account_text
        sheet["B3"] = card_text
        sheet["C2"] = 2026
        buffer = BytesIO()
        resource.save(buffer)
        scope = {"sheet": "Fixture", "rows": (2, 3), "columns": (2, 2)}

        masked = veil(source_text, store, detector=self.detector, policy=_POLICY)
        self.assertNotIn(account, masked.text)
        self.assertNotIn(card, masked.text)
        self.assertIn("로 입금해 주세요.", masked.text)
        self.assertIn("에요.", masked.text)
        self.assertEqual(unveil(masked.text, masked.keyset_id, store), source_text)

        source_file = buffer.getvalue()
        preview = xlsx.preview(
            source_file, detector=self.detector, policy=_POLICY, **scope
        )
        self.assertEqual(
            [(match.unit, match.kind, match.start, match.end) for match in preview],
            [
                (
                    "B2",
                    "ACCOUNT",
                    account_text.index(account),
                    account_text.index(account) + len(account),
                ),
                (
                    "B3",
                    "CARD",
                    card_text.index(card),
                    card_text.index(card) + len(card),
                ),
            ],
        )
        result = xlsx.veil(
            source_file, store, detector=self.detector, policy=_POLICY, **scope
        )
        hidden_file = load_workbook(BytesIO(result.data))
        self.addCleanup(hidden_file.close)
        self.assertNotIn(account, hidden_file.active["B2"].value)
        self.assertNotIn(card, hidden_file.active["B3"].value)
        self.assertEqual(hidden_file.active["C2"].value, 2026)
        restored = load_workbook(
            BytesIO(xlsx.unveil(result.data, result.keyset_id, store))
        )
        self.addCleanup(restored.close)
        self.assertEqual(restored.active["B2"].value, account_text)
        self.assertEqual(restored.active["B3"].value, card_text)

    def test_rejects_a_malformed_expiry_and_keeps_the_separate_account(self):
        value = "1111 22 3333333 카카오뱅크"
        text = f"카드번호: 1000 0000 0000 0000 12/29１, {value}로 입금하세요."
        matches = self.detector(text)
        self.assertEqual(
            [(match.kind, text[match.start : match.end]) for match in matches],
            [("ACCOUNT", value)],
        )

    def test_fixed_schedule_has_200_distinct_trials(self):
        order = trials()
        self.assertEqual(len(order), 200)
        self.assertEqual(len(set(order)), 200)
        self.assertEqual(len({trial.focus for trial in order}), 200)

    def test_stops_at_first_version_that_meets_both_targets_and_passes_e2e(self):
        near = {
            "targets": {
                "ACCOUNT": {"hits": 99, "spans": 100},
                "CARD": {"hits": 98, "spans": 100},
            }
        }
        reached = {
            "targets": {
                "ACCOUNT": {"hits": 99, "spans": 100},
                "CARD": {"hits": 99, "spans": 100},
            }
        }
        for quality in (near, reached):
            for values in quality["targets"].values():
                values["precision"] = 1
        output = StringIO()
        with (
            patch.object(runner, "learn", return_value=({}, {})),
            patch.object(runner, "controlled", return_value=0),
            patch.object(
                runner, "quality", side_effect=[near] * 5 + [reached, reached]
            ),
            patch.object(
                runner,
                "_timed_e2e",
                return_value={"passed": True, "text_ms": 1, "xlsx_ms": 2},
            ),
            redirect_stdout(output),
        ):
            runner.run([], 200, object())
        rows = [json.loads(row) for row in output.getvalue().splitlines()]
        self.assertEqual(
            [row["phase"] for row in rows], ["reference", "trial", "trial", "summary"]
        )
        self.assertEqual([row["reached"] for row in rows[1:3]], [False, True])
        self.assertEqual(rows[-1]["best"], "v2.22")
