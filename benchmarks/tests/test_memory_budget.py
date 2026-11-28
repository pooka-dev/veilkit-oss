import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.memory_budget import _require_envelope, _same_row


class MemoryBudgetTests(unittest.TestCase):
    def test_xlsx_oracle_checks_both_value_and_type(self):
        self.assertTrue(_same_row((True, 2, "x"), (True, 2, "x")))
        self.assertFalse(_same_row((1, 2, "x"), (True, 2, "x")))
        self.assertFalse(_same_row((True, 2.0, "x"), (True, 2, "x")))
        self.assertFalse(_same_row((True, 2), (True, 2, "x")))
        self.assertFalse(_same_row(None, (True, 2, "x")))

    def test_rejects_unbounded_memory_swap_and_cpu(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        limits = {
            "memory.max": "999948288",
            "memory.swap.max": "0",
            "cpu.max": "200000 100000",
        }
        for invalid, value in (
            ("memory.max", "max"),
            ("memory.max", "1000000001"),
            ("memory.swap.max", "1"),
            ("cpu.max", "300000 100000"),
        ):
            with self.subTest(metric=invalid, value=value):
                for name, contents in (limits | {invalid: value}).items():
                    (directory / name).write_text(contents, encoding="ascii")
                with (
                    patch("benchmarks.memory_budget._CGROUP", directory),
                    self.assertRaises(ValueError),
                ):
                    _require_envelope()
