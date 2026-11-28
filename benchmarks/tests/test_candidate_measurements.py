import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.candidate_measurements import Candidate, compare, timing_lock
from benchmarks.run import nearest_rank


class TimingLockTests(unittest.TestCase):
    def test_releases_the_native_lock_after_an_error(self):
        with TemporaryDirectory() as directory:
            lock_path = Path(directory) / "timing.lock"
            with self.assertRaisesRegex(ValueError, "stopped"), timing_lock(lock_path):
                raise ValueError("stopped")
            with timing_lock(lock_path):
                self.assertTrue(lock_path.is_file())


class CandidateMeasurementsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch("benchmarks.candidate_measurements.timing_lock", new=nullcontext)
        )

    def test_qualification_failure_keeps_all_completed_samples(self):
        candidates = (
            Candidate("verified", "1", lambda: "expected", lambda _: ()),
            Candidate("unqualified", "2", lambda: "residual", lambda _: ("residual",)),
        )
        verified, unqualified = compare(candidates, samples=3, warmups=1)

        self.assertEqual(verified["status"], "verified")
        self.assertEqual(verified["failed_checks"], {})
        self.assertEqual(unqualified["status"], "unqualified")
        self.assertEqual(unqualified["failed_checks"], {"residual": 3})
        for record in (verified, unqualified):
            self.assertEqual(record["sample_count"], 3)
            self.assertEqual(record["p95_ns"], nearest_rank(record["samples_ns"], 95))

    def test_candidate_error_preserves_earlier_samples_and_other_candidates(self):
        outcomes = iter(("verified", "verified"))
        candidates = (
            Candidate("early-error", "1", lambda: next(outcomes), lambda _: ()),
            Candidate("verified", "1", lambda: "expected", lambda _: ()),
        )
        early_error, verified = compare(candidates, samples=3, warmups=1)

        self.assertEqual(early_error["status"], "error")
        self.assertEqual(early_error["error_type"], "StopIteration")
        self.assertEqual(early_error["failed_iteration"], 3)
        self.assertEqual(early_error["sample_count"], 1)
        self.assertEqual(verified["status"], "verified")
        self.assertEqual(verified["sample_count"], 3)

    def test_oracle_exception_keeps_timing_and_later_samples(self):
        values = iter(("ok", "invalid", "ok"))

        def verify(value):
            if value == "invalid":
                raise ValueError("unexpected output")
            return ()

        (result,) = compare(
            (Candidate("candidate", "1", lambda: next(values), verify),),
            samples=3,
            warmups=0,
        )
        self.assertEqual(result["status"], "unqualified")
        self.assertEqual(result["sample_count"], 3)
        self.assertEqual(result["failed_checks"], {"verification raised ValueError": 1})
