import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.pressure import main, run_setting
from benchmarks.run import nearest_rank
from benchmarks.workloads import Case


class PressureTests(unittest.TestCase):
    def test_sqlite_cli_verifies_all_operations_and_separates_queue_time(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "report.json"
            status = main(
                [
                    "--workload",
                    "sqlite.roundtrip",
                    "--workers",
                    "1",
                    "--workers",
                    "2",
                    "--samples",
                    "3",
                    "--out",
                    str(target),
                ]
            )
            content = target.read_text(encoding="utf-8")
        self.assertEqual(status, 0)
        self.assertNotIn("example.invalid", content)
        self.assertNotIn("keysets.sqlite3", content)
        first, second = json.loads(content)["workloads"]
        self.assertEqual(first["fixture_sha256"], second["fixture_sha256"])
        self.assertEqual(first["oracle_sha256"], second["oracle_sha256"])
        for workers, row in enumerate((first, second), start=1):
            self.assertEqual(row["workers"], workers)
            self.assertEqual(row["samples_verified"], 3)
            service = row["service_samples_ns"]
            queue = row["queue_samples_ns"]
            inclusive = row["queue_inclusive_samples_ns"]
            self.assertEqual(len(service), 3)
            self.assertEqual(
                inclusive,
                [work + wait for work, wait in zip(service, queue, strict=True)],
            )
            self.assertEqual(row["service_p95_ns"], nearest_rank(service, 95))
            self.assertEqual(row["queue_inclusive_p95_ns"], nearest_rank(inclusive, 95))
            self.assertGreater(row["throughput_ops_per_second"], 0)

    def test_oracle_failure_does_not_publish_aggregates(self):
        good = Case(b"warmup", True, lambda: True, bool)
        bad = Case(b"sample", True, lambda: False, bool)
        with patch("benchmarks.pressure._cases", return_value=[good, bad, good]):
            row = run_setting("detect.medium", workers=1, samples=2)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["stage"], "measurement")
        self.assertEqual(row["samples_verified"], 1)
        self.assertEqual(row["failures"], {"VerificationError": 1})
        self.assertNotIn("service_p95_ns", row)
        self.assertNotIn("throughput_ops_per_second", row)
