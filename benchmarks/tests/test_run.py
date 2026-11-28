import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.run import main, measure_case, nearest_rank, run_workload
from benchmarks.workloads import Case, Unavailable, Workload


class BenchmarksTests(unittest.TestCase):
    def test_nearest_rank_with_unsorted_samples_and_small_sample_sizes(self):
        samples = list(reversed(range(1, 21)))
        self.assertEqual(nearest_rank(samples, 50), 10)
        self.assertEqual(nearest_rank(samples, 95), 19)
        self.assertEqual(nearest_rank([10, 1], 95), 10)

    def test_setup_and_verification_are_outside_sample_timer(self):
        events = []

        def clock():
            events.append("clock")
            return len(events)

        def operation():
            events.append("operation")
            return True

        def verify(output):
            events.append("verify")
            return output

        case = Case(b"input", True, operation, verify)
        with patch("benchmarks.run.perf_counter_ns", clock):
            self.assertEqual(measure_case(case, warmups=1, samples=2), [2, 2])
        self.assertEqual(events, ["clock", "operation", "clock", "verify"] * 3)

    def test_invalid_results_never_publish_latency_numbers(self):
        workload = Workload(
            "test", lambda _: Case(b"fixture", 7, lambda: 6, lambda value: value == 7)
        )
        report = run_workload("wrong", workload, warmups=0, samples=1)
        self.assertEqual(report["status"], "failed")
        self.assertNotIn("samples_ns", report)
        self.assertNotIn("p95_ns", report)

    def test_optional_workloads_explain_a_skip(self):
        def unavailable(_):
            raise Unavailable("Synthetic missing dependency")

        workload = Workload("test", unavailable)
        report = run_workload("missing", workload, warmups=0, samples=1)
        self.assertEqual(report["status"], "skipped")
        self.assertEqual(report["reason"], "Synthetic missing dependency")

    def test_runtime_errors_are_recorded_without_input_details(self):
        def failed():
            raise OSError("Exception details may contain input")

        workload = Workload(
            "test", lambda _: Case(b"fixture", True, failed, lambda value: value)
        )
        report = run_workload("error", workload, warmups=0, samples=1)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["phase"], "measure")
        self.assertEqual(report["error_type"], "OSError")
        self.assertNotIn("samples_ns", report)
        self.assertNotIn("Exception details", str(report))

    def test_cli_reports_raw_timings_and_oracle_fingerprints(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "report.json"
            code = main(
                [
                    "--samples",
                    "2",
                    "--warmups",
                    "1",
                    "--workload",
                    "detect.short",
                    "--out",
                    str(target),
                ]
            )
            payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual((payload["samples"], payload["warmups"]), (2, 1))
        (sample,) = payload["workloads"]
        self.assertEqual(sample["id"], "detect.short")
        self.assertEqual(sample["status"], "ok")
        self.assertEqual(len(sample["samples_ns"]), 2)
        self.assertEqual(sample["p95_ns"], max(sample["samples_ns"]))
        self.assertRegex(sample["fixture_sha256"], r"^[0-9a-f]{64}$")
        self.assertRegex(sample["oracle_sha256"], r"^[0-9a-f]{64}$")
