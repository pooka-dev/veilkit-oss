"""Compare the public Python and Rust XLSX mask and restore paths."""

import argparse
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from openpyxl import Workbook, load_workbook
from veilkit import SQLiteKeysetStore, xlsx, xlsx_bulk

from .run import VerificationError, _dump_report, _environment, nearest_rank
from .workloads import _canonical, _token

_HEADER = ("Email", "Customer", "Status", "Notes", "Amount", "Active", "Outside")
_ADAPTERS = {"python": xlsx, "rust": xlsx_bulk}


def _fixture(size):
    rows = (_HEADER,) + tuple(
        (
            f"record-{number:05}@example.invalid",
            f"합성 고객 {number:05}",
            ("Open", "Pending", "Closed")[number % 3],
            "일반 상담 문장",
            number,
            number % 2 == 0,
            f"outside-{number:05}@example.invalid",
        )
        for number in range(size)
    )
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Bulk")
    for row in rows:
        sheet.append(row)
    output = BytesIO()
    book.save(output)
    book.close()
    return rows, output.getvalue()


def _read_values(data):
    book = load_workbook(BytesIO(data), read_only=True, data_only=False)
    try:
        if book.sheetnames != ["Bulk"]:
            raise VerificationError(
                "The XLSX sample has an unexpected worksheet layout."
            )
        return tuple(book["Bulk"].values)
    finally:
        book.close()


def _expected_mask(rows, mode, keyset_id):
    width = 4 if mode == "all" else 1
    ordinals = {}
    masked = [rows[0]]
    for row in rows[1:]:
        tokens = []
        for value in row[:width]:
            ordinal = ordinals.setdefault(value, len(ordinals) + 1)
            tokens.append(_token(keyset_id, ordinal))
        masked.append((*tokens, *row[width:]))
    return tuple(masked)


def _summary(samples):
    return {
        "samples_ns": samples,
        "p50_ns": nearest_rank(samples, 50),
        "p95_ns": nearest_rank(samples, 95),
    }


def _compare(size, mode, rounds, warmups):
    rows, data = _fixture(size)
    observations = {
        name: {"mask": [], "restore": [], "roundtrip": []} for name in _ADAPTERS
    }
    with TemporaryDirectory(prefix="veilkit-xlsx-bulk-") as scratch:
        key = token_bytes(32)
        paths = {name: Path(scratch) / f"{name}.sqlite3" for name in _ADAPTERS}
        stores = {
            name: SQLiteKeysetStore(path, key=key) for name, path in paths.items()
        }
        names = tuple(_ADAPTERS)
        for iteration in range(warmups + rounds):
            for name in names if iteration % 2 == 0 else names[::-1]:
                adapter = _ADAPTERS[name]
                start = perf_counter_ns()
                masked = adapter.pseudonymize(
                    data, stores[name], columns=(1, 4), mode=mode
                )
                saved = perf_counter_ns()
                reopened = SQLiteKeysetStore(paths[name], key=key)
                restored = adapter.restore(masked.data, masked.keyset_id, reopened)
                finished = perf_counter_ns()
                if (
                    _read_values(masked.data)
                    != _expected_mask(rows, mode, masked.keyset_id)
                    or _read_values(restored) != rows
                ):
                    raise VerificationError(
                        "The XLSX output does not match the values oracle."
                    )
                if iteration >= warmups:
                    observations[name]["mask"].append(saved - start)
                    observations[name]["restore"].append(finished - saved)
                    observations[name]["roundtrip"].append(finished - start)
    return {
        "rows": size,
        "columns": len(_HEADER),
        "mode": mode,
        "fixture_sha256": sha256(_canonical(rows)).hexdigest(),
        "archive_bytes": len(data),
        "correctness": "every masked and restored value checked",
        "variants": {
            name: {stage: _summary(samples) for stage, samples in measures.items()}
            for name, measures in observations.items()
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, action="append")
    parser.add_argument("--mode", choices=("all", "pii"), action="append")
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--warmups", type=int, default=2)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    sizes = args.rows or (2_000, 20_000)
    modes = args.mode or ("all",)
    if min(sizes) < 1 or max(sizes) > 100_000 or args.samples < 1 or args.warmups < 0:
        parser.error(
            "Expected 1–100,000 rows, positive samples and nonnegative warmups."
        )
    start = datetime.now(UTC)
    report = {
        "schema_version": 1,
        "started_at_utc": start.isoformat(),
        "environment": _environment(),
        "native_wheel_version": version("veilkit-native-xlsx"),
        "storage": "AES-256-GCM SQLite keyset",
        "clock": "perf_counter_ns",
        "percentile": "nearest_rank",
        "samples": args.samples,
        "warmups": args.warmups,
        "workloads": [
            _compare(size, mode, args.samples, args.warmups)
            for size in sizes
            for mode in modes
        ],
        "finished_at_utc": datetime.now(UTC).isoformat(),
    }
    _dump_report(report, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
