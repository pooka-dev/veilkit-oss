import unittest
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from veilkit import Policy, SQLiteKeysetStore, detect, unveil, veil

ACCOUNT = "농협 322-66-366729"
TRANSFER = f"정산은 {ACCOUNT}로 처리하세요."
CARD = "1000-0000-0000-0000"
UNVERIFIED_CARD = "4000-0000-0000-0000"
KR = Policy.kr()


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
                    [(m.kind, text[m.start : m.end]) for m in detect(text, policy=KR)],
                    [("ACCOUNT", expected)],
                )
        self.assertEqual(detect(TRANSFER, policy=Policy(regions=("US",))), [])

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
                for match in detect(text, policy=KR)
                if match.kind == "ACCOUNT"
            ],
            [],
        )

    def test_long_input_preserves_financial_cues_after_local_checks(self):
        prefix = "공개 텍스트만 포함합니다. " * 24
        many_candidates = "공개 참조 11111 22222 33333\n" * 5
        for body, kind, expected in (
            ("119-77-123456 농협은행으로 확인", "ACCOUNT", "119-77-123456 농협은행"),
            ("Ｎ Ｈ 119-77-123456", "ACCOUNT", "Ｎ Ｈ 119-77-123456"),
            ("현대카드 4000-0000-0000-0002", "CARD", "현대카드 4000-0000-0000-0002"),
            (many_candidates + TRANSFER, "ACCOUNT", ACCOUNT),
        ):
            for policy in (KR, Policy.for_regions("KR", "US")):
                text = prefix + body
                with self.subTest(body=body, policy=policy):
                    self.assertEqual(
                        [
                            (match.kind, text[match.start : match.end])
                            for match in detect(text, policy=policy)
                        ],
                        [(kind, expected)],
                    )

    def test_ascii_financial_rules_keep_unicode_decimal_boundaries(self):
        for text in (
            "농협 ９119-77-123456",
            "현대카드 ９4000-0000-0000-0002",
            "카드번호: ٤4000000000000002",
        ):
            with self.subTest(text=text):
                self.assertEqual(detect(text, policy=KR), [])

    def test_invalid_luhn_requires_adjacent_strong_card_cue(self):
        for text, expected in (
            (f"현대카드 {CARD}로", f"현대카드 {CARD}"),
            (f"{CARD} 삼성카드로", f"{CARD} 삼성카드"),
            (f"카드번호: {CARD}", CARD),
            (f"{CARD} 삼성카드와 비교", f"{CARD} 삼성카드"),
            (f"{CARD} KB국민카드에서 결제", f"{CARD} KB국민카드"),
        ):
            self.assertEqual(
                [(m.kind, text[m.start : m.end]) for m in detect(text, policy=KR)],
                [("CARD", expected)],
            )
        negatives = (CARD, f"현대 {CARD}", f"현대카드 참고 {CARD}", f"주문 {CARD}")
        self.assertFalse(
            any(m.kind == "CARD" for text in negatives for m in detect(text, policy=KR))
        )

    def test_opt_in_financial_recall_marks_complete_financial_spans(self):
        policy = Policy.kr(korean_finance=True)
        cases = (
            ("계좌는 시티은행-884-19-004562로", "ACCOUNT", "시티은행-884-19-004562"),
            ("입금은 시티은행88419004562로", "ACCOUNT", "시티은행88419004562"),
            ("672-008301-42-851 시티은행으로", "ACCOUNT", "672-008301-42-851 시티은행"),
            (
                "현대 다이너스카드 3000 000000 0012로",
                "CARD",
                "현대 다이너스카드 3000 000000 0012",
            ),
            (f"VISA{UNVERIFIED_CARD}", "CARD", f"VISA{UNVERIFIED_CARD}"),
            (UNVERIFIED_CARD, "CARD", UNVERIFIED_CARD),
        )
        for text, kind, value in cases:
            with self.subTest(text=text):
                hits = [
                    (m.kind, text[m.start : m.end]) for m in detect(text, policy=policy)
                ]
                self.assertEqual(hits, [(kind, value)])
        for policy in (
            None,
            KR,
            Policy.kr(korean_finance=True, kinds=("ACCOUNT",)),
        ):
            self.assertEqual(detect(UNVERIFIED_CARD, policy=policy), [])
        with self.assertRaisesRegex(ValueError, "KR region"):
            Policy.eu(korean_finance=True)

    def test_opt_in_financial_recall_respects_record_and_number_boundaries(self):
        policy = Policy.kr(korean_finance=True)
        negatives = (
            f"배송 번호 {UNVERIFIED_CARD}",
            f"{UNVERIFIED_CARD}원입니다",
            f"금액 {UNVERIFIED_CARD}",
            f"serial {UNVERIFIED_CARD}",
            f"identifierA{UNVERIFIED_CARD}",
            f"MODEL-{UNVERIFIED_CARD}",
            f"일반코드-{UNVERIFIED_CARD}",
            f"order {UNVERIFIED_CARD}",
            f"{UNVERIFIED_CARD}Z",
            f"{UNVERIFIED_CARD}-123",
            f"{UNVERIFIED_CARD} 12",
            f"12 - {UNVERIFIED_CARD}",
            f"{UNVERIFIED_CARD} - 12",
            f"1:{UNVERIFIED_CARD}:2",
            f"12 – {UNVERIFIED_CARD}",
            f"{UNVERIFIED_CARD} 배송 번호",
            f"{UNVERIFIED_CARD.replace('-', '.')} 버전",
            "카드번호; 4000000000000000",
            "시티은행\n884 19 004562",
            "팀 이름: 우리 123 456 7890 자료입니다.",
            "시티은행 111234567890원으로",
            "시티은행-884-19-004562 63",
            "휴대폰: 010-1234-5678",
            "시티은행-010-1234-5678",
            "계좌: 3333 333333 3333",
            "계좌: 3333 333333 33333",
            "계좌: 기업은행 3333 333333 3333",
            "계좌번호: 카카오뱅크 3333-333333-3333",
            "계좌번호는 3333-333333-3333",
            "account_no: 3333-333333-3333",
        )
        for text in negatives:
            with self.subTest(text=text):
                self.assertEqual(
                    detect(text, policy=policy), detect(text, policy=KR)
                )

    def test_financial_recall_keeps_adjacent_spans_separate(self):
        policy = Policy.kr(korean_finance=True)
        token = "[[veilkit:0123456789abcdef0123456789abcdef:1]]"
        self.assertEqual(detect(f"4000 0000 {token} 0000 0000", policy=policy), [])
        separated = f"12 {token} {UNVERIFIED_CARD}"
        self.assertEqual([m.kind for m in detect(separated, policy=policy)], ["CARD"])
        text = "시티은행 123-45-678901 시티은행 321-54-109876"
        hits = [(m.kind, text[m.start : m.end]) for m in detect(text, policy=policy)]
        self.assertEqual(
            hits,
            [
                ("ACCOUNT", "시티은행 123-45-678901"),
                ("ACCOUNT", "시티은행 321-54-109876"),
            ],
        )
        policy_with_numbers = Policy.kr(korean_finance=True, numbers=True)
        self.assertEqual(
            [m.kind for m in detect(UNVERIFIED_CARD, policy=policy_with_numbers)],
            ["CARD"],
        )

    def test_opt_in_keeps_declared_account_type_and_whole_value(self):
        policy = Policy.kr(korean_finance=True)
        for text, value in (
            ("계좌번호: 119-77-123456 예시수취인", "119-77-123456 예시수취인"),
            ('"account number": "4000-0000-0000-0000"', UNVERIFIED_CARD),
            (
                '"account number":' + " " * 100 + '"4000-0000-0000-0000"',
                UNVERIFIED_CARD,
            ),
            (
                '"account number"' + " " * 100 + ': "4000-0000-0000-0000"',
                UNVERIFIED_CARD,
            ),
            ("계좌번호: [우리 4000-0000-0000-0000]", "[우리 4000-0000-0000-0000]"),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    [
                        (m.kind, text[m.start : m.end])
                        for m in detect(text, policy=policy)
                    ],
                    [("ACCOUNT", value)],
                )
                self.assertEqual(
                    detect(
                        text,
                        policy=Policy.kr(korean_finance=True, kinds=("CARD",)),
                    ),
                    [],
                )

    def test_opt_in_handles_card_expiry_quantity_and_unicode_boundaries(self):
        policy = Policy.kr(korean_finance=True)
        cases = (
            ("공개 카드 1000 0000 0000 0000", "1000 0000 0000 0000"),
            ("카드번호: 1000 0000 0000 0000 12/29입니다.", "1000 0000 0000 0000"),
            ("하나 1000-0000-0000-0000 1자리 메모", "하나 1000-0000-0000-0000"),
            *(
                (
                    f"NH 프라임한국 {CARD}{separator}{digit}입니다.",
                    f"NH 프라임한국 {CARD}{separator}{digit}",
                )
                for separator in (" ", "\t", "\u00a0", "\u2009", "\u202f", "-")
                for digit in ("9", "９", "٩")
            ),
        )
        for text, value in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    [
                        (m.kind, text[m.start : m.end])
                        for m in detect(text, policy=policy)
                    ],
                    [("CARD", value)],
                )
        for text in (
            f"Å{CARD}",
            f"{CARD}Ω",
            f"９{CARD}",
            f"SKU {CARD}",
            "시티은행업 123 456 789012",
            "119-77-123456 시티은행업",
        ):
            with self.subTest(text=text):
                self.assertEqual(detect(text, policy=policy), [])

    def test_opt_in_masks_account_with_a_final_unicode_group(self):
        policy = Policy.kr(korean_finance=True)
        for digit in ("7", "７", "٧"):
            value = f"국민은행 119 77 123456\u00a0{digit}"
            text = f"계좌번호는 {value}입니다."
            with self.subTest(digit=digit):
                self.assertEqual(
                    [
                        (hit.kind, text[hit.start : hit.end])
                        for hit in detect(text, policy=policy)
                    ],
                    [("ACCOUNT", value)],
                )

    def test_opt_in_finance_masks_and_restores_in_both_token_modes(self):
        temporary = self.enterContext(TemporaryDirectory())
        store = SQLiteKeysetStore(Path(temporary) / "keysets.sqlite", plaintext=True)
        text = f"카드 확인 {UNVERIFIED_CARD}로 진행"
        for token_mode in ("key", "length"):
            masked = veil(
                text,
                store,
                token_mode=token_mode,
                policy=Policy.kr(korean_finance=True),
            )
            self.assertNotIn(UNVERIFIED_CARD, masked.text)
            self.assertEqual(
                unveil(masked.text, masked.keyset_id, store, token_mode=token_mode),
                text,
            )

    def test_text_round_trip_both_token_modes(self):
        temporary = self.enterContext(TemporaryDirectory())
        store = SQLiteKeysetStore(Path(temporary) / "keysets.sqlite", plaintext=True)
        for token_mode in ("key", "length"):
            masked = veil(TRANSFER, store, token_mode=token_mode, policy=KR)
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
                        source, store, token_mode=token_mode, policy=KR, **options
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
