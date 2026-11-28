import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.stability_summary import summarize


class StabilitySummaryTests(unittest.TestCase):
    def test_verifies_sample_percentile_and_rejects_corrupted_window(self):
        records = [
            {
                "event": "start",
                "started_at_utc": "2026-11-27T09:00:00+00:00",
                "deadline_at_utc": "2026-11-27T09:05:00+00:00",
                "interval_seconds": 300,
                "planned_windows": 1,
                "workload_ids": ["case"],
                "samples_per_workload": 3,
                "sources": {"module": "test-digest"},
            },
            {
                "event": "window",
                "number": 1,
                "slot": 0,
                "scheduled_at_utc": "2026-11-27T09:00:00+00:00",
                "started_at_utc": "2026-11-27T09:00:00.01+00:00",
                "workloads": [
                    {
                        "id": "case",
                        "status": "ok",
                        "samples_ns": [10, 30, 20],
                        "p95_ns": 30,
                        "fixture_sha256": "input",
                        "oracle_sha256": "oracle",
                    }
                ],
            },
            {
                "event": "finish",
                "finished_at_utc": "2026-11-27T09:05:00+00:00",
                "windows": 1,
                "missed_windows": 0,
                "failed_or_skipped_workloads": 0,
            },
        ]
        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.jsonl"
            path.write_text("\n".join(map(json.dumps, records)), encoding="utf-8")
            valid = summarize(path)
            self.assertFalse(valid["integrity_errors"])
            self.assertEqual(valid["workloads"]["case"]["window_p95_median_ns"], 30)

            records[1]["workloads"][0]["p95_ns"] = 20
            path.write_text("\n".join(map(json.dumps, records)), encoding="utf-8")
            self.assertTrue(summarize(path)["integrity_errors"])

            records[1]["workloads"][0]["p95_ns"] = 30
            records[1]["scheduled_at_utc"] = "2026-11-27T09:01:00+00:00"
            path.write_text("\n".join(map(json.dumps, records)), encoding="utf-8")
            self.assertIn(
                "Window 1 has the wrong scheduled time",
                summarize(path)["integrity_errors"],
            )
