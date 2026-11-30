import unittest
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from veilkit import DetectionPolicy, SQLiteKeysetStore, detect, unveil, veil

ACCOUNT = "농협 322-66-366729"
TRANSFER = f"정산은 {ACCOUNT}로 처리하세요."
CARD = "1000-0000-0000-0000"


class FinancialContextTests(unittest.TestCase):
    def test_account_uses_attached_bank_but_excludes_particle(self):
        for text, expected in (
            (TRANSFER, ACCOUNT),
            ("이체 296 469 785871 케이뱅크로", "296 469 785871 케이뱅크"),
            ("부산은행 872 4564 7112 38", "부산은행 872 4564 7112 38"),
            ("ＢＮＫ부산은행 119-77-123456", "ＢＮＫ부산은행 119-77-123456"),
            ("우리 111-22-333333", "우리 111-22-333333"),
            ("N H 119-77-123456", "N H 119-77-123456"),
            ("농 협 119-77-123456", "농 협 119-77-123456"),
            ("119-77-123456 농협은행과 확인", "119-77-123456 농협은행"),
            ("계좌 번호: 119 7711 23456", "119 7711 23456"),
            ("계좌 12 345 119-77-123456", "119-77-123456"),
            ("계좌번호: 119 7711 23456", "119 7711 23456"),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    [(m.kind, text[m.start : m.end]) for m in detect(text)],
                    [("ACCOUNT", expected)],
                )
        self.assertEqual(detect(TRANSFER, policy=DetectionPolicy(regions=("US",))), [])

    def test_account_negatives_keep_ordinary_numbers(self):
        negatives = (
            "우리 팀은 123-45-678901 주문을 처리했다.",
            "국민 서비스는 2025-12-01에 열린다.",
            "하나 2025-12-01 자료입니다.",
            "우리 123 456 7890 자료입니다.",
            "국민 12 345 6789 통계입니다.",
            "국민, 하나, 우리 세 단어",
            "농협",
            "우리 123-45-678901 주문을 처리했다.",
            "하나 12-34-567890 주문이 왔다.",
            "우리 1234567890원 할인",
            "하나 1234567890개 주문",
            "농협 123 45 67890원",
            "myaccount 119 7711 23456",
            "농협 주문번호 123-45-678901",
            "농협 예약번호 123 45 678901",
            "농협 12345678900 원 할인",
            "농협 1234567890만 원 할인",
            "우리 010-1234-5678",
            "하나은행 1,234,567원",
            "국민 900101-1234567",
            "서울시 성북구 달빛길 45",
            "카드 주문 123 456 789",
        )
        self.assertEqual(
            [
                (index, match.kind)
                for index, text in enumerate(negatives)
                for match in detect(text)
                if match.kind == "ACCOUNT"
            ],
            [],
        )

    def test_invalid_luhn_requires_adjacent_strong_card_cue(self):
        for text, expected in (
            (f"현대카드 {CARD}로", f"현대카드 {CARD}"),
            (f"{CARD} 삼성카드로", f"{CARD} 삼성카드"),
            (f"카드번호: {CARD}", CARD),
            (f"{CARD} 삼성카드와 비교", f"{CARD} 삼성카드"),
            (f"{CARD} KB국민카드에서 결제", f"{CARD} KB국민카드"),
        ):
            self.assertEqual(
                [(m.kind, text[m.start : m.end]) for m in detect(text)],
                [("CARD", expected)],
            )
        negatives = (CARD, f"현대 {CARD}", f"현대카드 참고 {CARD}", f"주문 {CARD}")
        self.assertFalse(
            any(m.kind == "CARD" for text in negatives for m in detect(text))
        )

    def test_text_round_trip_both_token_modes(self):
        temporary = self.enterContext(TemporaryDirectory())
        store = SQLiteKeysetStore(Path(temporary) / "keysets.sqlite", plaintext=True)
        for token_mode in ("key", "length"):
            masked = veil(TRANSFER, store, token_mode=token_mode)
            self.assertNotIn(ACCOUNT, masked.text)
            self.assertIn("로 처리하세요.", masked.text)
            self.assertEqual(
                unveil(masked.text, masked.keyset_id, store, token_mode=token_mode),
                TRANSFER,
            )

    @unittest.skipUnless(
        all(find_spec(name) for name in ("docx", "lxml", "openpyxl")),
        "install document extras",
    )
    def test_office_adapters_use_same_span_and_restore(self):
        from docx import Document
        from openpyxl import Workbook, load_workbook
        from test_hwpx import _make_hwpx, _section
        from veilkit.documents import docx, hwpx, xlsx

        temporary = self.enterContext(TemporaryDirectory())
        store = SQLiteKeysetStore(Path(temporary) / "keysets.sqlite", plaintext=True)

        word, output = Document(), BytesIO()
        word.add_paragraph(TRANSFER)
        word.save(output)
        word_source = output.getvalue()

        book, output = Workbook(), BytesIO()
        book.active["A1"] = TRANSFER
        book.save(output)
        book_source = output.getvalue()
        book.close()

        hwp_source = _make_hwpx(
            _section(f"<hp:p><hp:run><hp:t>{TRANSFER}</hp:t></hp:run></hp:p>")
        )

        def hwpx_text(data):
            with ZipFile(BytesIO(data)) as archive:
                return archive.read("Contents/section0.xml").decode()

        for adapter, source, read, options in (
            (
                docx,
                word_source,
                lambda data: Document(BytesIO(data)).paragraphs[0].text,
                {},
            ),
            (
                xlsx,
                book_source,
                lambda data: load_workbook(BytesIO(data)).active["A1"].value,
                {"header_rows": 0},
            ),
            (hwpx, hwp_source, hwpx_text, {}),
        ):
            for token_mode in ("key", "length"):
                with self.subTest(adapter=adapter.__name__, token_mode=token_mode):
                    masked = adapter.veil(
                        source, store, token_mode=token_mode, **options
                    )
                    self.assertNotIn("농협", read(masked.data))
                    self.assertNotIn("322-66-366729", read(masked.data))
                    self.assertIn("로 처리하세요.", read(masked.data))
                    restored = adapter.unveil(
                        masked.data, masked.keyset_id, store, token_mode=token_mode
                    )
                    self.assertIn(TRANSFER, read(restored))
                    if token_mode == "length":
                        self.assertEqual(restored, source)
