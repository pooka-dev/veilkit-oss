import os
import random
import sqlite3
import stat
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from veilkit import (
    KeysetNotFoundError,
    SQLiteKeysetStore,
    detect,
    detect_pii,
    pseudonymize,
    restore,
    unveil,
    unveil_with_spans,
    veil,
)
from veilkit._detection import _RULES, _merge_matches, _rule_candidates


class DetectionTests(unittest.TestCase):
    def test_numbers_cover_unicode_decimals_and_preserve_pii_priority(self):
        token = f"[[veilkit:{'a' * 32}:1]]"
        source = f"demo8@example.org {token} -1,234.50 ６．０ ١٬٠٠٠٫٥ +.5 1.2e-4 1.e-3."
        self.assertEqual([match.kind for match in detect(source)], ["EMAIL"])
        self.assertEqual(
            [
                (match.kind, source[match.start : match.end])
                for match in detect(source, numbers=True)
            ],
            [
                ("EMAIL", "demo8@example.org"),
                ("NUMBER", "-1,234.50"),
                ("NUMBER", "６．０"),
                ("NUMBER", "١٬٠٠٠٫٥"),
                ("NUMBER", "+.5"),
                ("NUMBER", "1.2e-4"),
                ("NUMBER", "1.e-3"),
            ],
        )

    def test_nouns_use_source_offsets_and_keep_particles(self):
        token = f"[[veilkit:{'a' * 32}:cell:1]]"
        source = f"{token}🙂 부산에서 고양이 두 마리를 봤다"
        tokens = [
            SimpleNamespace(start=2, len=2, tag="NNP"),
            SimpleNamespace(start=4, len=2, tag="JKB"),
            SimpleNamespace(start=7, len=3, tag="NNG"),
            SimpleNamespace(start=11, len=1, tag="MM"),
            SimpleNamespace(start=13, len=2, tag="NNB"),
        ]
        with patch("veilkit._detection._tokenize_korean", return_value=tokens):
            found = detect(source, nouns=True)
        self.assertEqual(
            [(match.kind, source[match.start : match.end]) for match in found],
            [("NOUN", "부산"), ("NOUN", "고양이"), ("NOUN", "마리")],
        )

    def test_rule_landmarks_match_a_full_scan_on_mixed_unicode(self):
        randomizer = random.Random(261127013)
        fragments = (
            "...a!b@example.test",
            "식별-000229-3000000",
            "000-00-00000",
            "3782 822463 10005",
            "4000 0000 0000 0000 006",
            "+82 (2) 0000-0000",
            "계좌 12-34-56",
            "여권 M123A4567",
            "192.0.2.237.",
            "공개 🚀 안내",
            "２８０",
            "١٢.",
            "broken @",
            "\0",
            "\ud800",
        )
        for _ in range(1200):
            separator = randomizer.choice(("\n", " ", " · ", "", "\t", ",", "-"))
            text = separator.join(
                randomizer.choices(fragments, k=randomizer.randrange(1, 8))
            )
            self.assertEqual(
                detect_pii(text), _merge_matches(_rule_candidates(text, _RULES))
            )

    def test_detects_pooka_rule_categories(self):
        examples = [
            ("문의user@example.org", "EMAIL", "user@example.org"),
            ("메일 first!last@example.org", "EMAIL", "first!last@example.org"),
            ("메일 ...user@example.org", "EMAIL", "user@example.org"),
            ("주민등록번호 000229-3000000", "RRN", "000229-3000000"),
            ("주민번호-000229-3000000", "RRN", "000229-3000000"),
            ("사업자 000-00-00000", "BIZNO", "000-00-00000"),
            ("카드 4111-1111-1111-1111", "CARD", "4111-1111-1111-1111"),
            ("전화 +82-10-0000-0000", "PHONE", "+82-10-0000-0000"),
            ("전화 (02) 0000-0000", "PHONE", "(02) 0000-0000"),
            ("전화 +82 (2) 0000-0000", "PHONE", "+82 (2) 0000-0000"),
            ("전화070-0000-0000으로", "PHONE", "070-0000-0000"),
            ("전화 +82 (70) 0000-0000", "PHONE", "+82 (70) 0000-0000"),
            ("전화 +82-070-0000-0000", "PHONE", "+82-070-0000-0000"),
            ("대표번호 1588-0000", "PHONE", "1588-0000"),
            ("계좌 123-45-67890", "ACCOUNT", "123-45-67890"),
            ("여권 M00000000", "PASSPORT", "M00000000"),
            ("IP 192.0.2.1.", "IP", "192.0.2.1"),
        ]
        text = "🙂 " + ", ".join(example[0] for example in examples)
        actual = [
            (match.kind, text[match.start : match.end]) for match in detect_pii(text)
        ]
        self.assertEqual(actual, [(kind, value) for _, kind, value in examples])

    def test_rejects_invalid_or_out_of_context_candidates(self):
        self.assertEqual(
            detect_pii(
                "000230-3000001, 000-00-00001, 4111-1111-1111-1112, "
                "123-45-67890, M00000000, 999.0.2.1, 010\n0000-0000, "
                "900000-000229-3000000"
            ),
            [],
        )

    def test_non_geographic_phone_leaves_order_ids_and_number_fragments_alone(self):
        for text in (
            "주문번호: 1588-0000",
            "계좌번호: 070-0000-0000",
            "tracking code: 1644-0000",
            "1588-1600년",
            "1600-1700년의 기록입니다.",
            "가격 1500-2000원까지 지원합니다.",
            "가격 1500-2000원짜리 상품입니다.",
            "2024-1588-0000",
            "1588-0000-2024",
            "https://example.test/1588-0000",
            "1588-0000ABC",
            "９070-0000-0000",
            "070-000-0000",
            "1422-0000",
        ):
            with self.subTest(text=text):
                self.assertNotIn("PHONE", {match.kind for match in detect_pii(text)})

    def test_preserves_account_spans_and_phone_punctuation(self):
        account = "신한은행 070-0000-0000"
        text = f"계좌: {account}\n1. 1588-0000: 1번\n2. 070-0000-0000일 수 있습니다."
        self.assertEqual(
            [(hit.kind, text[hit.start:hit.end]) for hit in detect_pii(text)],
            [("ACCOUNT", account), ("PHONE", "1588-0000"), ("PHONE", "070-0000-0000")],
        )

    def test_non_geographic_phone_overrides_generic_number(self):
        text = "070-0000-0000, 1588-0000, 수량 42"
        self.assertEqual(
            [(hit.kind, text[hit.start : hit.end]) for hit in detect(text, numbers=True)],
            [("PHONE", "070-0000-0000"), ("PHONE", "1588-0000"), ("NUMBER", "42")],
        )

    def test_covers_a_longer_account_overlapping_a_phone(self):
        value = "010-0000-0000-123456"
        text = f"계좌 {value} 끝"
        (match,) = detect_pii(text)
        self.assertEqual(text[match.start : match.end], value)

    def test_detects_grouped_card_followed_by_phone(self):
        text = "4111 1111 1111 1111 010-0000-0000"
        actual = [
            (match.kind, text[match.start : match.end]) for match in detect_pii(text)
        ]
        self.assertEqual(
            actual, [("CARD", "4111 1111 1111 1111"), ("PHONE", "010-0000-0000")]
        )

    def test_detects_cards_without_consuming_separate_numeric_fields(self):
        for prefix, card, suffix in (
            ("2", "4111111111111111", "3"),
            ("2", "3782 822463 10005", "2"),
            ("1", "4000 0000 0000 0000 006", "12"),
            ("2", "4000 0000 0000 0000 006", "12"),
            ("1234", "4111 1111 1111 1111", "3"),
        ):
            with self.subTest(prefix=prefix, card=card, suffix=suffix):
                text = f"카드 {prefix} {card} {suffix}"
                (match,) = detect_pii(text)
                self.assertEqual(match.kind, "CARD")
                self.assertEqual(text[match.start : match.end], card)

    def test_card_without_a_network_first_digit_needs_a_strong_cue(self):
        # Checksum-valid like some timestamps and counters, at 13, 15 and 16 digits.
        for number in ("1700000000004", "100000000000009", "0000000000000000"):
            with self.subTest(number=number):
                self.assertEqual(list(detect_pii(f"주문 {number}")), [])
                text = f"카드번호 {number}"
                (match,) = detect_pii(text)
                self.assertEqual(
                    (match.kind, text[match.start : match.end]), ("CARD", number)
                )
        # Only a 16-digit number may fail the checksum.
        self.assertEqual(list(detect_pii("카드번호 100000000000008")), [])


class KeysetTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "keysets.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)

    def test_length_preserves_offsets_and_distinct_equal_length_values(self):
        source = "🙂 XX 전화 010-0000-0000 / aa@example.org / bb@example.org / 공개 42"
        matches = detect(source)
        originals = [source[match.start : match.end] for match in matches]
        self.assertEqual(
            originals, ["010-0000-0000", "aa@example.org", "bb@example.org"]
        )
        masked = veil(source, self.store, token_mode="length")
        expected = source
        for original in originals:
            expected = expected.replace(original, "X" * len(original))
        self.assertEqual(masked.text, expected)
        reopened = SQLiteKeysetStore(self.path, plaintext=True)
        trace = unveil_with_spans(
            masked.text, masked.keyset_id, reopened, token_mode="length"
        )
        self.assertEqual(trace.text, source)
        self.assertEqual(
            [(span.start, span.end, span.original) for span in trace.spans],
            [
                (match.start, match.end, original)
                for match, original in zip(matches, originals, strict=True)
            ],
        )
        self.assertEqual(
            unveil(masked.text, masked.keyset_id, reopened, token_mode="length"), source
        )

    def test_length_restoration_rejects_edited_artifacts_and_the_wrong_mode(self):
        masked = veil("연락 aa@example.org", self.store, token_mode="length")
        changed = masked.text.replace("연락", "전화")
        self.assertEqual(len(changed), len(masked.text))
        with self.assertRaises(KeysetNotFoundError):
            unveil(changed, masked.keyset_id, self.store, token_mode="length")
        with self.assertRaises(KeysetNotFoundError):
            restore(f"[[veilkit:{masked.keyset_id}:1]]", masked.keyset_id, self.store)
        keyed = veil("연락 aa@example.org", self.store, token_mode="key")
        with self.assertRaises(KeysetNotFoundError):
            unveil(keyed.text, keyed.keyset_id, self.store, token_mode="length")
        with self.assertRaisesRegex(ValueError, "token_mode"):
            veil("aa@example.org", self.store, token_mode="unknown")
        with self.assertRaisesRegex(ValueError, "token_mode"):
            unveil(keyed.text, keyed.keyset_id, self.store, token_mode="unknown")

    def test_full_length_mask_and_empty_keysets_round_trip(self):
        for source in ("", "한글 e\u0301 🙂\n\ud83d\ude00"):
            with self.subTest(source=source):
                masked = pseudonymize(
                    source, self.store, mode="all", token_mode="length"
                )
                self.assertEqual(masked.text, "X" * len(source))
                self.assertEqual(
                    restore(
                        masked.text, masked.keyset_id, self.store, token_mode="length"
                    ),
                    source,
                )

    def test_new_names_restore_legacy_keys_and_optional_matches(self):
        source = "금액 -34.50, 참조 ９, 연락처 demo@example.org"
        legacy = pseudonymize(source, self.store)
        self.assertEqual(unveil(legacy.text, legacy.keyset_id, self.store), source)
        self.assertEqual(detect(source), detect_pii(source))

        result = veil(legacy.text, self.store, numbers=True)
        self.assertIn(legacy.text.split()[-1], result.text)
        self.assertNotIn("-34.50", result.text)
        self.assertNotIn("９", result.text)
        self.assertEqual(restore(result.text, result.keyset_id, self.store), legacy.text)
        trace = unveil_with_spans(result.text, result.keyset_id, self.store)
        self.assertEqual(trace.text, legacy.text)
        self.assertEqual([span.original for span in trace.spans], ["-34.50", "９"])

    def test_detector_flags_reject_non_booleans(self):
        with self.assertRaisesRegex(TypeError, "must be booleans"):
            detect("", numbers=1)
        with self.assertRaisesRegex(TypeError, "must be booleans"):
            veil("", self.store, nouns="false")

    def test_requires_an_encryption_key_by_default_before_creating_a_file(self):
        path = self.path.with_name("missing-key.sqlite3")
        for settings in ({}, {"key": None}, {"plaintext": False}):
            with self.subTest(settings=settings):
                with self.assertRaisesRegex(ValueError, "encryption key is required"):
                    SQLiteKeysetStore(path, **settings)
                self.assertFalse(path.exists())

    def test_rejects_ambiguous_plaintext_settings_before_creating_a_file(self):
        path = self.path.with_name("ambiguous-mode.sqlite3")
        with self.assertRaisesRegex(TypeError, "plaintext must be a bool"):
            SQLiteKeysetStore(path, plaintext="false")
        with self.assertRaisesRegex(ValueError, "with plaintext=True"):
            SQLiteKeysetStore(path, key=b"x" * 32, plaintext=True)
        self.assertFalse(path.exists())

    def test_restores_repeated_values_and_preserves_other_text_after_reopening(self):
        original = "🙂 user@example.org\r\n연락 010-0000-0000 / user@example.org"
        masked = pseudonymize(original, self.store)
        email = f"[[veilkit:{masked.keyset_id}:1]]"
        phone = f"[[veilkit:{masked.keyset_id}:2]]"
        self.assertEqual(masked.text, f"🙂 {email}\r\n연락 {phone} / {email}")
        self.assertEqual(
            restore(
                masked.text, masked.keyset_id, SQLiteKeysetStore(self.path, plaintext=True)
            ),
            original,
        )

    def test_restores_reordered_tokens_and_leaves_unrecognized_tokens(self):
        first = pseudonymize("user@example.org 또는 010-0000-0000", self.store)
        email, _, phone = first.text.split()
        second = pseudonymize("user@example.org", self.store)
        self.assertNotEqual(email, second.text)
        unknown = f"[[veilkit:{first.keyset_id}:3]]"
        altered = f"[[veilkit:{first.keyset_id}:01]]"
        output = f"{phone}, {email}, {email}, {second.text}, {unknown}, {altered}"
        self.assertEqual(
            restore(output, first.keyset_id, self.store),
            f"010-0000-0000, user@example.org, user@example.org, {second.text}, {unknown}, {altered}",
        )
        self.assertEqual(restore(first.text, second.keyset_id, self.store), first.text)

    def test_persists_keysets_without_matches(self):
        for text in ("", "공개 안내문"):
            with self.subTest(text=text):
                masked = pseudonymize(text, self.store)
                self.assertEqual(masked.text, text)
                self.assertEqual(
                    restore(
                        masked.text,
                        masked.keyset_id,
                        SQLiteKeysetStore(self.path, plaintext=True),
                    ),
                    text,
                )

    def test_missing_ordinal_does_not_shift_the_remaining_mappings(self):
        masked = pseudonymize("user@example.org / 010-0000-0000", self.store)
        email, _, _ = masked.text.split()
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "DELETE FROM keyset_entries WHERE keyset_id = ? AND ordinal = 1",
                (masked.keyset_id,),
            )
        self.assertEqual(
            restore(masked.text, masked.keyset_id, self.store),
            f"{email} / 010-0000-0000",
        )

    def test_rejects_missing_and_malformed_keyset_ids(self):
        other_store = SQLiteKeysetStore(
            self.path.with_name("other.sqlite3"), plaintext=True
        )
        masked = pseudonymize("user@example.org", other_store)
        with self.assertRaises(KeysetNotFoundError):
            restore(masked.text, masked.keyset_id, self.store)
        with self.assertRaises(ValueError):
            restore(masked.text, "bad-keyset-id", self.store)

    def test_database_does_not_store_the_entire_input(self):
        pseudonymize("비공개 메모 user@example.org / user@example.org", self.store)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT original FROM keyset_entries").fetchall(),
                [("user@example.org",)],
            )

    def test_write_failure_rolls_back_the_whole_keyset(self):
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                """
                CREATE TRIGGER fail_second_entry
                BEFORE INSERT ON keyset_entries
                WHEN NEW.ordinal = 2
                BEGIN
                    SELECT RAISE(ABORT, 'forced test failure');
                END
                """
            )
        original = "user@example.org 및 010-0000-0000"
        with self.assertRaises(sqlite3.IntegrityError):
            pseudonymize(original, self.store)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM keysets").fetchone(), (0,)
            )
            self.assertEqual(
                connection.execute("SELECT count(*) FROM keyset_entries").fetchone(),
                (0,),
            )
            connection.execute("DROP TRIGGER fail_second_entry")
        result = pseudonymize(original, self.store)
        self.assertEqual(restore(result.text, result.keyset_id, self.store), original)

    def test_rejects_an_unrelated_sqlite_database_without_changes(self):
        path = self.path.with_name("unrelated.sqlite3")
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("CREATE TABLE unrelated (value TEXT)")
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            SQLiteKeysetStore(path, plaintext=True)
        self.assertEqual(path.read_bytes(), before)

    @unittest.skipUnless(os.name == "posix", "POSIX file modes required")
    def test_creates_a_private_database(self):
        mode = stat.S_IMODE(self.path.stat().st_mode)
        self.assertEqual(mode & 0o077, 0)

    def test_concurrent_writers_get_independent_keysets(self):
        path = self.path.with_name("new.sqlite3")
        originals = [f"문의 user{number}@example.org" for number in range(12)]

        def write(original):
            return pseudonymize(original, SQLiteKeysetStore(path, plaintext=True))

        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(write, originals))
        self.assertEqual(len({result.keyset_id for result in results}), len(originals))
        reopened = SQLiteKeysetStore(path, plaintext=True)
        self.assertEqual(
            [restore(result.text, result.keyset_id, reopened) for result in results],
            originals,
        )
