import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from veilkit import SQLiteKeysetStore, pseudonymize

from benchmarks.qualify_formats import Score, TextProbe, _check_text, run_qualification


class FormatQualificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = run_qualification()

    def test_expected_targets_and_controls_pass_in_every_format(self):
        results = self.report["formats"]
        self.assertTrue(self.report["passed"], results)
        self.assertEqual(
            {
                name: (
                    row["valid_inputs"],
                    row["positive_targets"],
                    row["negative_controls"],
                )
                for name, row in results.items()
            },
            {
                "core": (8, 5, 3),
                "xlsx": (1, 2, 4),
                "pdf": (1, 2, 1),
                "docx": (1, 2, 1),
                "hwpx": (1, 2, 1),
                "image": (1, 1, 1),
            },
        )
        self.assertTrue(
            all(row["expected_rejections"] == 1 for row in results.values())
        )

    def test_expected_opaque_residues_are_recorded_separately(self):
        results = self.report["formats"]
        self.assertEqual(
            {
                name: row["outside_scope_residues"]
                for name, row in results.items()
                if row["outside_scope_residues"]
            },
            {"xlsx": 3, "docx": 1, "hwpx": 1},
        )
        self.assertEqual(
            sum(row["scrubbed_surface_controls"] for row in results.values()), 4
        )
        self.assertEqual(
            sum(row["scrubbed_surface_residues"] for row in results.values()), 0
        )
        self.assertNotIn("@example.test", json.dumps(self.report))

    def test_partial_token_is_counted_as_visible_residue(self):
        value = "one@example.test"
        original = "prefix" + value
        with TemporaryDirectory() as directory:
            path = Path(directory) / "keys.sqlite3"
            masked = pseudonymize(value, SQLiteKeysetStore(path, plaintext=True))
            score = Score()
            _check_text(
                score,
                TextProbe("partial-test", original, original),
                "prefix" + masked.text,
                original,
                masked.keyset_id,
                SQLiteKeysetStore(path, plaintext=True),
            )
        self.assertEqual(score.counts["misses"], 1)
        self.assertEqual(score.counts["visible_residues"], 1)
        self.assertEqual(score.counts["overmasks"], 0)
        self.assertEqual(score.counts["restore_mismatches"], 0)
