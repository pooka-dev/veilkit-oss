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
    Match,
    Policy,
    SQLiteKeysetStore,
    detect,
    veil,
    unveil,
    unveil_with_spans,
)
from veilkit._detection import (
    _RULES,
    _demote_shadowed_cards,
    _merge_matches,
    _non_geographic_phones,
    _rule_candidates,
)
from veilkit._regions import international_phones, regional_matches

# These tests cover the South Korean rules that 0.3 applied by default.
KR = Policy.kr()


class DetectionTests(unittest.TestCase):
    def test_numbers_cover_unicode_decimals_and_preserve_pii_priority(self):
        token = f"[[veilkit:{'a' * 32}:1]]"
        source = f"demo8@example.org {token} -1,234.50 ６．０ ١٬٠٠٠٫٥ +.5 1.2e-4 1.e-3."
        self.assertEqual([match.kind for match in detect(source, policy=KR)], ["EMAIL"])
        self.assertEqual(
            [
                (match.kind, source[match.start : match.end])
                for match in detect(source, numbers=True, policy=KR)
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
        # The analyzer reads the whole input with the token blanked out.
        offset = len(token)
        tokens = [
            SimpleNamespace(start=offset + 2, len=2, tag="NNP"),
            SimpleNamespace(start=offset + 4, len=2, tag="JKB"),
            SimpleNamespace(start=offset + 7, len=3, tag="NNG"),
            SimpleNamespace(start=offset + 11, len=1, tag="MM"),
            SimpleNamespace(start=offset + 13, len=2, tag="NNB"),
        ]
        with patch("veilkit._detection._tokenize_korean", return_value=tokens):
            found = detect(source, nouns=True, policy=KR)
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
            # Run every rule without the substring and digit guards.
            explicit = set()
            candidates = _rule_candidates(
                text, _RULES, None, explicit, korean=True, korean_language=False
            )
            candidates.extend(
                Match(*span) for span in regional_matches(text, ("KR",), None)
            )
            phones = [(hit.start, hit.end) for hit in candidates if hit.kind == "PHONE"]
            candidates.extend(
                Match(start, end, "PHONE")
                for start, end in international_phones(text)
                if not any(left <= start < right for left, right in phones)
            )
            _demote_shadowed_cards(candidates, explicit)
            merged = _merge_matches(candidates, None, explicit)
            extra = list(_non_geographic_phones(text, merged))
            self.assertEqual(
                detect(text, policy=Policy.kr(languages=())),
                _merge_matches(merged + extra) if extra else merged,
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
            (match.kind, text[match.start : match.end]) for match in detect(text, policy=KR)
        ]
        self.assertEqual(actual, [(kind, value) for _, kind, value in examples])

    def test_rejects_invalid_or_out_of_context_candidates(self):
        self.assertEqual(
            detect(
                "000230-3000001, 000-00-00001, 4111-1111-1111-1112, "
                "123-45-67890, M00000000, 999.0.2.1, 010\n0000-0000, "
                "900000-000229-3000000",
                policy=KR,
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
                self.assertNotIn("PHONE", {match.kind for match in detect(text, policy=KR)})

    def test_preserves_account_spans_and_phone_punctuation(self):
        account = "신한은행 070-0000-0000"
        text = f"계좌: {account}\n1. 1588-0000: 1번\n2. 070-0000-0000일 수 있습니다."
        self.assertEqual(
            [(hit.kind, text[hit.start:hit.end]) for hit in detect(text, policy=KR)],
            [("ACCOUNT", account), ("PHONE", "1588-0000"), ("PHONE", "070-0000-0000")],
        )

    def test_non_geographic_phone_overrides_generic_number(self):
        text = "070-0000-0000, 1588-0000, 수량 42"
        self.assertEqual(
            [(hit.kind, text[hit.start : hit.end]) for hit in detect(text, numbers=True, policy=KR)],
            [("PHONE", "070-0000-0000"), ("PHONE", "1588-0000"), ("NUMBER", "42")],
        )

    def test_covers_a_longer_account_overlapping_a_phone(self):
        value = "010-0000-0000-123456"
        text = f"계좌 {value} 끝"
        (match,) = detect(text, policy=KR)
        self.assertEqual(text[match.start : match.end], value)

    def test_detects_grouped_card_followed_by_phone(self):
        text = "4111 1111 1111 1111 010-0000-0000"
        actual = [
            (match.kind, text[match.start : match.end]) for match in detect(text, policy=KR)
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
                (match,) = detect(text, policy=KR)
                self.assertEqual(match.kind, "CARD")
                self.assertEqual(text[match.start : match.end], card)

    def test_card_without_a_network_first_digit_needs_a_strong_cue(self):
        # Checksum-valid like some timestamps and counters, at 13, 15 and 16 digits.
        for number in ("1700000000004", "100000000000009", "0000000000000000"):
            with self.subTest(number=number):
                self.assertEqual(list(detect(f"주문 {number}", policy=KR)), [])
                text = f"카드번호 {number}"
                (match,) = detect(text, policy=KR)
                self.assertEqual(
                    (match.kind, text[match.start : match.end]), ("CARD", number)
                )
        # Only a 16-digit number may fail the checksum.
        self.assertEqual(list(detect("카드번호 100000000000008", policy=KR)), [])


class KeysetTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "keysets.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)

    def test_length_preserves_offsets_and_distinct_equal_length_values(self):
        source = "🙂 XX 전화 010-0000-0000 / aa@example.org / bb@example.org / 공개 42"
        matches = detect(source, policy=KR)
        originals = [source[match.start : match.end] for match in matches]
        self.assertEqual(
            originals, ["010-0000-0000", "aa@example.org", "bb@example.org"]
        )
        masked = veil(source, self.store, token_mode="length", policy=KR)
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
        masked = veil("연락 aa@example.org", self.store, token_mode="length", policy=KR)
        changed = masked.text.replace("연락", "전화")
        self.assertEqual(len(changed), len(masked.text))
        with self.assertRaises(KeysetNotFoundError):
            unveil(changed, masked.keyset_id, self.store, token_mode="length")
        with self.assertRaises(KeysetNotFoundError):
            unveil(f"[[veilkit:{masked.keyset_id}:1]]", masked.keyset_id, self.store)
        keyed = veil("연락 aa@example.org", self.store, token_mode="key", policy=KR)
        with self.assertRaises(KeysetNotFoundError):
            unveil(keyed.text, keyed.keyset_id, self.store, token_mode="length")
        with self.assertRaisesRegex(ValueError, "token_mode"):
            veil("aa@example.org", self.store, token_mode="unknown", policy=KR)
        with self.assertRaisesRegex(ValueError, "token_mode"):
            unveil(keyed.text, keyed.keyset_id, self.store, token_mode="unknown")

    def test_full_length_mask_and_empty_keysets_round_trip(self):
        for source, expected in (
            ("", ""),
            ("한글 e\u0301 🙂\n\ud83d\ude00", "XXXXXXX\nXX"),
        ):
            with self.subTest(source=source):
                masked = veil(
                    source, self.store, mode="all", token_mode="length"
                )
                self.assertEqual(masked.text, expected)
                self.assertEqual(
                    unveil(
                        masked.text, masked.keyset_id, self.store, token_mode="length"
                    ),
                    source,
                )
                flat = veil(
                    source,
                    self.store,
                    mode="all",
                    token_mode="length",
                    preserve_newlines=False,
                )
                self.assertEqual(flat.text, "X" * len(source))
                self.assertEqual(
                    unveil(
                        flat.text, flat.keyset_id, self.store, token_mode="length"
                    ),
                    source,
                )

    def test_number_layer_restores_before_the_earlier_keyset(self):
        source = "금액 -34.50, 참조 ９, 연락처 demo@example.org"
        first = veil(source, self.store, policy=KR)
        self.assertEqual(unveil(first.text, first.keyset_id, self.store), source)
        self.assertEqual([match.kind for match in detect(source, policy=KR)], ["EMAIL"])

        result = veil(first.text, self.store, numbers=True, policy=KR)
        self.assertIn(first.text.split()[-1], result.text)
        self.assertNotIn("-34.50", result.text)
        self.assertNotIn("９", result.text)
        self.assertEqual(unveil(result.text, result.keyset_id, self.store), first.text)
        trace = unveil_with_spans(result.text, result.keyset_id, self.store)
        self.assertEqual(trace.text, first.text)
        self.assertEqual([span.original for span in trace.spans], ["-34.50", "９"])

    def test_detector_flags_reject_non_booleans(self):
        with self.assertRaisesRegex(TypeError, "must be booleans"):
            detect("", numbers=1, policy=KR)
        with self.assertRaisesRegex(TypeError, "must be booleans"):
            veil("", self.store, nouns="false", policy=KR)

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
        masked = veil(original, self.store, policy=KR)
        email = f"[[veilkit:{masked.keyset_id}:1]]"
        phone = f"[[veilkit:{masked.keyset_id}:2]]"
        self.assertEqual(masked.text, f"🙂 {email}\r\n연락 {phone} / {email}")
        self.assertEqual(
            unveil(
                masked.text, masked.keyset_id, SQLiteKeysetStore(self.path, plaintext=True)
            ),
            original,
        )

    def test_restores_reordered_tokens_and_leaves_unrecognized_tokens(self):
        first = veil("user@example.org 또는 010-0000-0000", self.store, policy=KR)
        email, _, phone = first.text.split()
        second = veil("user@example.org", self.store, policy=KR)
        self.assertNotEqual(email, second.text)
        unknown = f"[[veilkit:{first.keyset_id}:3]]"
        altered = f"[[veilkit:{first.keyset_id}:01]]"
        output = f"{phone}, {email}, {email}, {second.text}, {unknown}, {altered}"
        self.assertEqual(
            unveil(output, first.keyset_id, self.store),
            f"010-0000-0000, user@example.org, user@example.org, {second.text}, {unknown}, {altered}",
        )
        self.assertEqual(unveil(first.text, second.keyset_id, self.store), first.text)

    def test_report_lists_tokens_left_unrestored_without_originals(self):
        first = veil("user@example.org 또는 010-0000-0000", self.store, policy=KR)
        email, _, phone = first.text.split()
        second = veil("other@example.org", self.store, policy=KR)
        unknown = f"[[veilkit:{first.keyset_id}:3]]"
        cell = f"[[veilkit:{first.keyset_id}:cell:1]]"
        altered = f"[[veilkit:{first.keyset_id}:01]]"
        truncated = f"[[veilkit:{first.keyset_id[:12]}"
        output = (
            f"{phone}, {unknown}, {email}, {second.text}, {cell}, {altered} "
            f"{truncated}"
        )
        trace = unveil_with_spans(output, first.keyset_id, self.store)
        self.assertEqual(trace.text, unveil(output, first.keyset_id, self.store))
        self.assertFalse(trace.report.complete)
        self.assertEqual(
            [
                (trace.text[token.start : token.end], token.reason)
                for token in trace.report.unrestored
            ],
            [
                (unknown, "missing"),
                (second.text, "other_keyset"),
                (cell, "missing"),
                (altered, "malformed"),
                (truncated, "malformed"),
            ],
        )
        self.assertNotIn("user@example.org", repr(trace.report))
        self.assertNotIn("010-0000-0000", repr(trace.report))

        clean = unveil_with_spans(first.text, first.keyset_id, self.store)
        self.assertTrue(clean.report.complete)
        self.assertEqual(clean.report.unrestored, ())
        length = veil("user@example.org", self.store, token_mode="length", policy=KR)
        self.assertTrue(
            unveil_with_spans(
                length.text, length.keyset_id, self.store, token_mode="length"
            ).report.complete
        )

        outer = veil(second.text, self.store, mode="all")
        nested = unveil_with_spans(outer.text, outer.keyset_id, self.store)
        self.assertEqual(nested.text, second.text)
        self.assertEqual(
            [(token.start, token.end, token.reason) for token in nested.report.unrestored],
            [(0, len(second.text), "other_keyset")],
        )
        whole_length = veil(second.text, self.store, mode="all", token_mode="length")
        nested_length = unveil_with_spans(
            whole_length.text, whole_length.keyset_id, self.store, token_mode="length"
        )
        self.assertEqual(nested_length.text, second.text)
        self.assertEqual(
            [
                (token.start, token.end, token.reason)
                for token in nested_length.report.unrestored
            ],
            [(0, len(second.text), "other_keyset")],
        )
        layered = veil(f"a@example.org {second.text} b", self.store, token_mode="length", policy=KR)
        trace = unveil_with_spans(
            layered.text, layered.keyset_id, self.store, token_mode="length"
        )
        self.assertEqual(
            [
                (trace.text[token.start : token.end], token.reason)
                for token in trace.report.unrestored
            ],
            [(second.text, "other_keyset")],
        )

    def test_rejects_stores_written_by_earlier_versions(self):
        for version in (1, 2):
            with self.subTest(version=version):
                legacy = self.path.with_name(f"legacy-{version}.sqlite3")
                with closing(sqlite3.connect(legacy)) as connection, connection:
                    connection.execute("CREATE TABLE keysets (keyset_id TEXT)")
                    connection.execute("PRAGMA application_id = 1447774548")
                    connection.execute(f"PRAGMA user_version = {version}")
                before = legacy.read_bytes()
                with self.assertRaisesRegex(ValueError, "0.3 or earlier"):
                    SQLiteKeysetStore(legacy, plaintext=True)
                self.assertEqual(legacy.read_bytes(), before)

    def test_persists_keysets_without_matches(self):
        for text in ("", "공개 안내문"):
            with self.subTest(text=text):
                masked = veil(text, self.store, policy=KR)
                self.assertEqual(masked.text, text)
                self.assertEqual(
                    unveil(
                        masked.text,
                        masked.keyset_id,
                        SQLiteKeysetStore(self.path, plaintext=True),
                    ),
                    text,
                )

    def test_missing_ordinal_does_not_shift_the_remaining_mappings(self):
        masked = veil("user@example.org / 010-0000-0000", self.store, policy=KR)
        email, _, _ = masked.text.split()
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "DELETE FROM keyset_entries WHERE keyset_id = ? AND ordinal = 1",
                (masked.keyset_id,),
            )
        self.assertEqual(
            unveil(masked.text, masked.keyset_id, self.store),
            f"{email} / 010-0000-0000",
        )

    def test_rejects_missing_and_malformed_keyset_ids(self):
        other_store = SQLiteKeysetStore(
            self.path.with_name("other.sqlite3"), plaintext=True
        )
        masked = veil("user@example.org", other_store, policy=KR)
        with self.assertRaises(KeysetNotFoundError):
            unveil(masked.text, masked.keyset_id, self.store)
        with self.assertRaises(ValueError):
            unveil(masked.text, "bad-keyset-id", self.store)

    def test_database_does_not_store_the_entire_input(self):
        veil("비공개 메모 user@example.org / user@example.org", self.store, policy=KR)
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
            veil(original, self.store, policy=KR)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM keysets").fetchone(), (0,)
            )
            self.assertEqual(
                connection.execute("SELECT count(*) FROM keyset_entries").fetchone(),
                (0,),
            )
            connection.execute("DROP TRIGGER fail_second_entry")
        result = veil(original, self.store, policy=KR)
        self.assertEqual(unveil(result.text, result.keyset_id, self.store), original)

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
            return veil(original, SQLiteKeysetStore(path, plaintext=True), policy=KR)

        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(write, originals))
        self.assertEqual(len({result.keyset_id for result in results}), len(originals))
        reopened = SQLiteKeysetStore(path, plaintext=True)
        self.assertEqual(
            [unveil(result.text, result.keyset_id, reopened) for result in results],
            originals,
        )
