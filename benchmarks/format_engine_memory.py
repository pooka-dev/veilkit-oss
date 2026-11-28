"""Check sequential public XLSX and PDF round trips inside the CPU-only envelope."""

import json
from argparse import ArgumentParser
from contextlib import closing
from io import BytesIO
from pathlib import Path
from platform import machine, release, system
from tempfile import TemporaryDirectory

import pymupdf
from openpyxl import Workbook, load_workbook
from veilkit import SQLiteKeysetStore, pdf, xlsx

from .memory_budget import _doc_values, _require_envelope
from .memory_fixtures import _documents

_CGROUP = Path("/sys/fs/cgroup")
_HEADER = ("Contact", "Number", "Active", "Label")
_ROWS = 20_000


def _row(index: int) -> tuple[str, int, bool, str]:
    return f"entry-{index:05d}@example.invalid", index, True, "public"


def _roundtrip_workbook(store: SQLiteKeysetStore) -> None:
    with closing(Workbook(write_only=True)) as workbook:
        sheet = workbook.create_sheet()
        sheet.append(_HEADER)
        for index in range(_ROWS):
            sheet.append(_row(index))
        stream = BytesIO()
        workbook.save(stream)
    masked = xlsx.pseudonymize(stream.getvalue(), store, engine="umya", columns=(1, 1))
    restored = xlsx.restore(masked.data, masked.keyset_id, store, engine="umya")
    with closing(load_workbook(BytesIO(restored), read_only=True)) as workbook:
        expected = (_row(index) for index in range(_ROWS))
        actual = iter(workbook.active.values)
        if next(actual) != _HEADER or any(
            row != reference for row, reference in zip(actual, expected, strict=True)
        ):
            raise ValueError("The restored workbook differs from the fixture")


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--host", help="Host platform when run in a VM or container")
    args = parser.parse_args()
    _require_envelope()
    with TemporaryDirectory() as directory:
        root = Path(directory)
        store = SQLiteKeysetStore(root / "keysets.db", key=bytes(range(32)))
        _roundtrip_workbook(store)
        xlsx_peak = int((_CGROUP / "memory.peak").read_text())
        _documents(root)
        source = (root / "report.pdf").read_bytes()
        masked = pdf.pseudonymize(source, store)
        restored = pdf.restore(masked.data, masked.keyset_id, store)
        lines = _doc_values("pdf", source)
        if _doc_values("pdf", restored) != lines:
            raise ValueError("The restored PDF differs from the fixture")
        result = {
            "verified": True,
            "environment": {
                "os": system(),
                "arch": machine(),
                "release": release(),
                "host": args.host,
            },
            "xlsx_rows": _ROWS,
            "xlsx_data_cells": _ROWS * len(_HEADER),
            "pdf_lines": len(lines),
            "pymupdf": pymupdf.VersionBind,
            "after_xlsx_peak_bytes": xlsx_peak,
            "combined_cgroup_peak_bytes": int((_CGROUP / "memory.peak").read_text()),
            "limit_bytes": int((_CGROUP / "memory.max").read_text()),
            "swap_cap_bytes": int((_CGROUP / "memory.swap.max").read_text()),
            "cpu_quota": (_CGROUP / "cpu.max").read_text().strip(),
            "events": dict(
                line.split()
                for line in (_CGROUP / "memory.events").read_text().splitlines()
            ),
        }
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
