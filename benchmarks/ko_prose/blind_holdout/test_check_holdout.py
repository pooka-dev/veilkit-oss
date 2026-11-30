import hashlib
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from check_holdout import (
    DATA_FILE,
    DIRECTORY,
    LOCKED_FILES,
    NEGATIVE_TYPES,
    STYLES,
    TYPES,
    Statistics,
    ValidationError,
    collect_statistics,
    format_statistics,
    require_coverage,
    verify_lock,
)


def record(identifier="sample", sentence="📎 김솜\n별님", spans=None):
    return dict(id=identifier, style="notice", text=sentence, spans=spans or [])


def positive(start, end, surface):
    return dict(start=start, end=end, type="PERSON", positive=True, surface=surface)


def collect(*records):
    return collect_statistics(json.dumps(row, ensure_ascii=False) for row in records)


class CorpusTests(unittest.TestCase):
    def test_frozen_corpus_meets_coverage_and_published_counts(self):
        verify_lock(DIRECTORY)
        with (DIRECTORY / DATA_FILE).open(encoding="utf-8") as corpus:
            stats = collect_statistics(corpus)
        require_coverage(stats)
        self.assertEqual(
            format_statistics(stats),
            (DIRECTORY / "STATS.md").read_text(encoding="utf-8"),
        )

    def test_unicode_offsets_on_untouched_text(self):
        stats = collect(record(spans=[positive(2, 8, "김솜\n별")]))
        self.assertEqual(stats.spans["notice", "PERSON", True], 1)
        with self.assertRaisesRegex(ValidationError, "surface does not match"):
            collect(record(spans=[positive(3, 9, "김솜\n별")]))
        with self.assertRaisesRegex(ValidationError, "surface does not match"):
            collect(record(spans=[positive(2, 8, "김솜\n별")]))

    def test_invalid_offsets(self):
        for start, end in [(-1, 2), (3, 3), (5, 3), (2, 10)]:
            with self.subTest(start=start, end=end):
                with self.assertRaisesRegex(ValidationError, "in-range"):
                    collect(record(spans=[positive(start, end, "김")]))
        with self.assertRaisesRegex(ValidationError, "integers"):
            collect(record(spans=[positive(False, 2, "📎 ")]))

    def test_whitespace_at_boundary_is_rejected(self):
        with self.assertRaisesRegex(ValidationError, "boundary"):
            collect(record(spans=[positive(1, 3, " 김")]))

    def test_overlap_duplicate_and_unsorted_spans_are_rejected(self):
        first = positive(0, 2, "하담")
        for other in [positive(1, 3, "담온"), first]:
            with self.subTest(other=other):
                with self.assertRaisesRegex(ValidationError, "ordered and disjoint"):
                    collect(record(sentence="하담온열", spans=[first, other]))
        with self.assertRaisesRegex(ValidationError, "ordered and disjoint"):
            collect(record(sentence="하담온열", spans=[positive(2, 4, "온열"), first]))

    def test_adjacent_and_repeated_surfaces_at_different_offsets_are_allowed(self):
        sentence = "하담온열, 하담"
        spans = [positive(0, 2, "하담"), positive(2, 4, "온열"), positive(6, 8, "하담")]
        self.assertEqual(sum(collect(record(sentence=sentence, spans=spans)).spans.values()), 3)

    def test_duplicate_ids_and_duplicate_sentences_are_rejected(self):
        with self.assertRaisesRegex(ValidationError, "line 2: duplicate ID"):
            collect(record(), record(sentence="테스트 원문"))
        with self.assertRaisesRegex(ValidationError, "line 2: duplicate sentence"):
            collect(record(sentence="김솜별 OK"), record("other", sentence="김솜별\nok"))

    def test_unknown_or_duplicate_json_fields_are_rejected(self):
        with self.assertRaisesRegex(ValidationError, "invalid record fields"):
            collect(dict(record(), notes="추가 필드"))
        with self.assertRaisesRegex(ValidationError, "duplicate JSON key"):
            collect_statistics(['{"id":"first","id":"second"}'])

    def test_polarity_must_be_boolean_and_controls_reason(self):
        span = positive(0, 3, "과장님")
        with self.assertRaisesRegex(ValidationError, "JSON boolean"):
            collect(record(sentence="과장님", spans=[dict(span, positive=0)]))
        invalid_spans = [dict(span, positive=False), dict(span, reason="job_title")]
        for invalid in invalid_spans:
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValidationError, "fields for its polarity"):
                    collect(record(sentence="과장님", spans=[invalid]))
        with self.assertRaisesRegex(ValidationError, "invalid negative reason"):
            collect(
                record(sentence="과장님", spans=[dict(span, positive=False, reason="public_body")])
            )
        allowed = dict(span, positive=False, reason="job_title")
        stats = collect(record(sentence="과장님", spans=[allowed]))
        self.assertEqual(stats.negative_reasons["job_title"], 1)

    def test_coverage_checks_all_minimums(self):
        stats = Statistics(
            sentences=Counter(dict.fromkeys(STYLES, 1)),
            spans=Counter(dict.fromkeys(((STYLES[0], label, True) for label in TYPES), 100)),
            negative_reasons=Counter(dict.fromkeys(NEGATIVE_TYPES, 1)),
        )
        with self.assertRaisesRegex(ValidationError, "300 sentences"):
            require_coverage(stats)
        stats.sentences[STYLES[0]] = 300
        stats.spans[STYLES[0], "ADDRESS", True] = 99
        with self.assertRaisesRegex(ValidationError, "100 positive ADDRESS"):
            require_coverage(stats)
        stats.spans[STYLES[0], "ADDRESS", True] = 100
        with self.assertRaisesRegex(ValidationError, "100 negative"):
            require_coverage(stats)
        stats.negative_reasons["job_title"] = 100
        require_coverage(stats)


class LockTests(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.directory = Path(temporary_directory.name)
        self.lock = self.directory / "LOCK"
        original = b"frozen\n"
        digest = hashlib.sha256(original).hexdigest()
        for filename in LOCKED_FILES:
            (self.directory / filename).write_bytes(original)
        self.lock.write_text(
            "".join(f"{digest}  {filename}\n" for filename in LOCKED_FILES),
            encoding="utf-8",
        )

    def test_lock_rejects_changes_to_either_frozen_file(self):
        verify_lock(self.directory)
        for filename in LOCKED_FILES:
            with self.subTest(filename=filename):
                asset = self.directory / filename
                original = asset.read_bytes()
                asset.write_bytes(b"changed\n")
                with self.assertRaisesRegex(ValidationError, f"SHA-256 mismatch for {filename}"):
                    verify_lock(self.directory)
                asset.write_bytes(original)

    def test_lock_cannot_replace_a_filename(self):
        manifest = self.lock.read_text(encoding="utf-8")
        self.lock.write_text(manifest.replace(DATA_FILE, "../other.jsonl"), encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "malformed LOCK entry"):
            verify_lock(self.directory)


if __name__ == "__main__":
    unittest.main()
