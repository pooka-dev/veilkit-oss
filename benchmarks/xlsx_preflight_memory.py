"""Measure traced Python memory separately from XLSX latency samples."""

import argparse
import gc
import tracemalloc
from collections.abc import Callable, Sequence
from hashlib import sha256
from pathlib import Path
from statistics import median

from veilkit import xlsx

from .run import _dump_report, _environment
from .xlsx_preflight import _fixture, _iterparse_preflight, _rows


def _peak(operation: Callable[[bytes], None], source: bytes) -> int:
    gc.collect()
    tracemalloc.start()
    try:
        operation(source)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def measure(rows: Sequence[int], repeat: int) -> dict:
    operations = {
        "iterparse": _iterparse_preflight,
        "streamed_target": xlsx._check_merge_budget,
    }
    records = []
    for size in rows:
        source = _fixture(_rows(size))
        for operation in operations.values():
            operation(source)
        samples: dict[str, list[int]] = {name: [] for name in operations}
        for index in range(repeat):
            names = tuple(operations)
            for name in names if index % 2 == 0 else reversed(names):
                samples[name].append(_peak(operations[name], source))
        records.append(
            {
                "rows": size,
                "input_sha256": sha256(source).hexdigest(),
                "input_bytes": len(source),
                "peak_traced_python_bytes": samples,
                "median_peak_traced_python_bytes": {
                    name: median(values) for name, values in samples.items()
                },
            }
        )
    return {
        "schema_version": 1,
        "environment": _environment(),
        "runs_per_variant": repeat,
        "method": "tracemalloc peak per XML preflight; source and warmup excluded",
        "workloads": records,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, action="append")
    parser.add_argument("--repeat", type=int, default=7)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    rows = tuple(dict.fromkeys(args.rows or (60, 2000)))
    if args.repeat < 1 or any(size < 1 for size in rows):
        parser.error("Expected positive row and repeat counts.")
    _dump_report(measure(rows, args.repeat), args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
