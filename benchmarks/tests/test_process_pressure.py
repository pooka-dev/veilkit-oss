import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.process_pressure import main, run_setting
from benchmarks.run import nearest_rank
from benchmarks.workloads import WORKLOADS


class ProcessPressureTests(unittest.TestCase):
    def test_measures_spawn_startup_service_and_parent_receipt(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "report.json"
            status = main(
                [
                    "--workers",
                    "1",
                    "--workers",
                    "2",
                    "--samples",
                    "2",
                    "--out",
                    str(target),
                ]
            )
            output = target.read_text(encoding="utf-8")

        self.assertEqual(status, 0)
        self.assertNotIn("example.invalid", output)
        report = json.loads(output)
        self.assertEqual(report["concurrency"], "process_pool_spawn_fixed_size_burst")
        self.assertEqual(
            report["workloads"][0]["fixture_sha256"],
            report["workloads"][1]["fixture_sha256"],
        )
        self.assertEqual(
            report["workloads"][0]["oracle_sha256"],
            report["workloads"][1]["oracle_sha256"],
        )
        for workers, row in enumerate(report["workloads"], start=1):
            self.assertEqual(row["workers"], workers)
            self.assertEqual(row["warmups"], workers)
            self.assertEqual(row["samples_verified"], 2)
            self.assertGreater(row["startup_ns"], 0)
            self.assertGreater(row["throughput_ops_per_second"], 0)
            service = row["service_samples_ns"]
            receipts = row["end_to_end_samples_ns"]
            self.assertEqual(len(service), 2)
            for work, receipt in zip(service, receipts, strict=True):
                self.assertLessEqual(work, receipt)
            self.assertEqual(row["service_p95_ns"], nearest_rank(service, 95))
            self.assertEqual(row["end_to_end_p95_ns"], nearest_rank(receipts, 95))

    def test_different_spans_with_same_count_fail_the_parent_oracle(self):
        workload = WORKLOADS["detect.medium"]
        verified = 0

        def prepare(directory):
            case = workload.make_case(directory)

            def check(spans):
                nonlocal verified
                verified += 1
                if verified > 1:
                    spans = [replace(spans[0], start=spans[0].start + 1), *spans[1:]]
                return case.verify(spans)

            return replace(case, verify=check)

        with patch.dict(
            WORKLOADS, {"detect.medium": replace(workload, prepare=prepare)}
        ):
            result = run_setting(workers=1, samples=1)
        self.assertEqual(result["stage"], "measurement")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failures"], {"VerificationError": 1})
        self.assertNotIn("end_to_end_p95_ns", result)
