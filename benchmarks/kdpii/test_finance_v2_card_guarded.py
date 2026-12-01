import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook, load_workbook
from veilkit import SQLiteKeysetStore, detect, unveil, veil
from veilkit.documents import xlsx

from benchmarks.kdpii.finance_v2_boundaries import frozen_v2191
from benchmarks.kdpii.finance_v2_card_guarded import guarded_v2524
from benchmarks.kdpii.finance_v2_card_residual import repairs
from benchmarks.kdpii.finance_v2_loop import _POLICY
from benchmarks.kdpii.finance_v2_selection import selections

_ACCOUNT = "SC제일은행 123-45-678901"
_NUMBER = "1000-0000-0000-0000"
_CARD = "KB 프라임한국 1000 0000 0000 0000"
_VALID_LONG = f"{_NUMBER} 9"


class GuardedFinanceTests(unittest.TestCase):
    def setUp(self):
        self.features = (
            {(4, 4, 4, 4): {"CARD": 12}, (3, 2, 6): {"ACCOUNT": 8}},
            {},
        )
        self.detector = guarded_v2524(frozen_v2191(self.features), self.features)

    def test_candidate_schedules_have_distinct_configurations(self):
        for schedule, count in ((selections(), 200), (repairs(), 96)):
            self.assertEqual(len(schedule), count)
            self.assertEqual(len(set(schedule)), count)

    def test_excludes_non_card_identifiers_and_existing_tokens(self):
        token = "[[veilkit:0123456789abcdef0123456789abcdef:1]]"
        for text in (
            f"AA{_NUMBER} 1자리를 확인합니다.",
            "공개 상태: OTP 카드 1000 0000 0000 0000",
        ):
            self.assertEqual(detect(text, policy=_POLICY, detector=self.detector), [])
        text = f"KB 프라임한국 {token} {_NUMBER}"
        first = text.index(token)
        end = first + len(token)
        self.assertTrue(
            all(hit.end <= first or hit.start >= end for hit in self.detector(text))
        )

    def test_exact_public_text_and_xlsx_round_trips_preserve_luhn_suffix(self):
        cases = [
            (
                "ACCOUNT",
                f"지금입금할{_ACCOUNT}, 확인해주세요.",
                _ACCOUNT,
                ", 확인해주세요.",
            ),
            ("CARD", f"{_CARD}에요.", _CARD, "에요."),
            ("CARD", f"하나 {_NUMBER} 1자리 메모하세요.", f"하나 {_NUMBER}", "1자리"),
            (
                "CARD",
                f"신한카드 {_VALID_LONG}입니다.",
                f"신한카드 {_VALID_LONG}",
                "입니다.",
            ),
            ("CARD", f"카드 {_NUMBER}로 결제.", _NUMBER, "카드 "),
        ]
        resource = Workbook()
        self.addCleanup(resource.close)
        sheet = resource.active
        sheet.title = "Fixture"
        for row, (_, text, _, _) in enumerate(cases, 2):
            sheet.cell(row, 2, text)
        sheet["C2"] = "범위 밖"
        buffer = BytesIO()
        resource.save(buffer)
        source = buffer.getvalue()
        scope = {"sheet": "Fixture", "rows": (2, 6), "columns": (2, 2)}
        with TemporaryDirectory() as directory:
            store = SQLiteKeysetStore(
                Path(directory) / "keysets.sqlite", key=b"\x44" * 32
            )
            for kind, text, target, remains in cases:
                found = detect(text, policy=_POLICY, detector=self.detector)
                self.assertEqual(
                    [(hit.kind, text[hit.start : hit.end]) for hit in found],
                    [(kind, target)],
                )
                result = veil(text, store, policy=_POLICY, detector=self.detector)
                self.assertNotIn(target, result.text)
                self.assertIn(remains, result.text)
                self.assertEqual(unveil(result.text, result.keyset_id, store), text)
                if target.endswith(_VALID_LONG):
                    self.assertNotIn(" 9입니다.", result.text)

            preview = xlsx.preview(
                source, detector=self.detector, policy=_POLICY, **scope
            )
            self.assertEqual(
                [(hit.unit, hit.kind, hit.start, hit.end) for hit in preview],
                [
                    (
                        f"B{row}",
                        kind,
                        text.index(target),
                        text.index(target) + len(target),
                    )
                    for row, (kind, text, target, _) in enumerate(cases, 2)
                ],
            )
            result = xlsx.veil(
                source, store, detector=self.detector, policy=_POLICY, **scope
            )
            masked = load_workbook(BytesIO(result.data))
            self.addCleanup(masked.close)
            self.assertEqual(masked.active["C2"].value, "범위 밖")
            self.assertNotIn(" 9입니다.", masked.active["B5"].value)
            restored = load_workbook(
                BytesIO(xlsx.unveil(result.data, result.keyset_id, store))
            )
            self.addCleanup(restored.close)
            self.assertEqual(
                [restored.active.cell(row, 2).value for row in range(2, 7)],
                [text for _, text, _, _ in cases],
            )
