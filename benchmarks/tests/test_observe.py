import json
import unittest
from datetime import UTC, datetime, timedelta
from io import StringIO
from unittest.mock import patch

from benchmarks.observe import observe


class ObserverTests(unittest.TestCase):
    def _observe(self, overshoot=0, *, duration=20, interval=5):
        base = datetime(2026, 11, 27, tzinfo=UTC)
        elapsed = 0

        def timer():
            return elapsed

        def sleep(seconds):
            nonlocal elapsed
            elapsed += seconds + overshoot

        def utc_now(_timezone):
            return base + timedelta(seconds=elapsed)

        output = StringIO()
        with (
            patch("benchmarks.observe.datetime") as wall_clock,
            patch("benchmarks.observe.monotonic", timer),
            patch("benchmarks.observe.sleep", sleep),
            patch("benchmarks.observe._source_digests", return_value={}),
            patch(
                "benchmarks.observe.run_suite",
                return_value={"workloads": [{"status": "ok"}]},
            ),
        ):
            wall_clock.now.side_effect = utc_now
            status = observe(
                output,
                deadline=base + timedelta(seconds=duration),
                interval=interval,
                identifiers=("detect.short",),
                samples=1,
                warmups=0,
            )
        return status, [json.loads(line) for line in output.getvalue().splitlines()]

    def test_counts_and_reports_each_slot_before_deadline(self):
        status, records = self._observe()
        self.assertEqual(status, 0)
        self.assertEqual([r["slot"] for r in records[1:-1]], [0, 1, 2, 3])
        self.assertEqual(records[-1]["missed_windows"], 0)

    def test_oversleep_past_deadline_is_a_partial_result(self):
        status, records = self._observe(overshoot=16)
        self.assertEqual(status, 1)
        self.assertEqual(records[-1]["windows"], 1)
        self.assertEqual(records[-1]["missed_windows"], 3)

    def test_fractional_cadence_keeps_each_slot_unique(self):
        status, records = self._observe(duration=4, interval=1.1)
        self.assertEqual(status, 0)
        self.assertEqual([r["slot"] for r in records[1:-1]], [0, 1, 2, 3])
        self.assertEqual(records[-1]["missed_windows"], 0)
