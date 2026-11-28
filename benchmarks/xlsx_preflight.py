"""Compare XLSX XML preflight implementations with paired synthetic samples."""

import argparse
import random
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from typing import Any
from unittest.mock import patch
from zipfile import ZipFile

from defusedxml.ElementTree import iterparse
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from veilkit import SQLiteKeysetStore, xlsx
from veilkit._files import PseudonymizedFile

from .run import VerificationError, _dump_report, _environment, nearest_rank
from .workloads import _canonical, _token

_SEED = 261127014
_HEADER = ("header@example.test", "Summary", None, "Count", "Excluded")
_ARCHIVE = (("record",), ("archive@example.test",))
_MERGE = "B1:C1"
_SHEET = "Contacts"
_SCOPES = (("small", 60), ("large", 2_000))
_VARIANTS = ("iterparse", "streamed_target")
_Row = tuple[str | int | None, ...]


def _iterparse_preflight(data: bytes) -> None:
    """Keep the prior element-iterator path as a control."""
    total = 0
    with ZipFile(BytesIO(data)) as archive:
        xml_parts, worksheets = xlsx._part_layout(archive)
        for item in archive.infolist():
            if item.filename not in xml_parts:
                continue
            usage = worksheets[item.filename]
            with archive.open(item) as source:
                for _, element in iterparse(source, events=("end",), forbid_dtd=True):
                    if usage and element.tag == xlsx._MERGE_TAG:
                        total += xlsx._merged_cell_count(element.attrib["ref"]) * usage
                        if total > xlsx._MAX_MERGED_CELLS:
                            raise ValueError("XLSX exceeds the merged-cell limit")
                    element.clear()


def _rows(size: int, keyset_id: str | None = None) -> tuple[_Row, ...]:
    rng = random.Random(_SEED)
    ordinals = {}
    rows: list[_Row] = [_HEADER]
    for number in range(2, size + 2):
        address = f"record{rng.randrange(16):02d}@example.test"
        ordinal = ordinals.setdefault(address, len(ordinals) + 1)
        value = address if keyset_id is None else _token(keyset_id, ordinal)
        rows.append(
            (
                f"연락처 {value}",
                rng.choice(("Open", "Closed", "Pending")),
                f"=D{number}*2",
                rng.randrange(1, 1_000),
                f"outside{number}@example.test",
            )
        )
    return tuple(rows)


def _fixture(rows: tuple[_Row, ...]) -> bytes:
    book = Workbook()
    try:
        sheet = book.active
        sheet.title = _SHEET
        for row in rows:
            sheet.append(row)
        sheet.merge_cells(_MERGE)
        sheet["A2"].font = Font(bold=True)
        archive = book.create_sheet("Archive")
        for row in _ARCHIVE:
            archive.append(row)
        buffer = BytesIO()
        book.save(buffer)
        return buffer.getvalue()
    finally:
        book.close()


def _matches(data: bytes, expected: tuple[_Row, ...]) -> bool:
    book = load_workbook(BytesIO(data), data_only=False)
    try:
        if book.sheetnames != [_SHEET, "Archive"]:
            return False
        sheet = book[_SHEET]
        return (
            tuple(sheet.values) == expected
            and all(
                sheet[f"C{row}"].data_type == "f" for row in range(2, len(expected) + 1)
            )
            and {str(merge) for merge in sheet.merged_cells.ranges} == {_MERGE}
            and sheet["A2"].font.bold
            and tuple(book["Archive"].values) == _ARCHIVE
        )
    finally:
        book.close()


def _roundtrip(
    data: bytes, store: SQLiteKeysetStore, path: Path
) -> tuple[PseudonymizedFile, bytes]:
    protected = xlsx.pseudonymize(data, store, sheet=_SHEET, columns=(1, 1))
    recovered = xlsx.restore(
        protected.data, protected.keyset_id, SQLiteKeysetStore(path, plaintext=True)
    )
    return protected, recovered


def _measure_paired(
    variants: dict[str, Callable[[bytes], None]],
    operation: Callable[[str], Any],
    verify: Callable[[Any], bool],
    warmups: int,
    samples: int,
) -> dict[str, Any]:
    raw: dict[str, list[int]] = {name: [] for name in _VARIANTS}
    for iteration in range(warmups + samples):
        order = _VARIANTS if iteration % 2 == 0 else _VARIANTS[::-1]
        for name in order:
            with patch.object(xlsx, "_check_merge_budget", variants[name]):
                start = perf_counter_ns()
                result = operation(name)
                elapsed = perf_counter_ns() - start
            if not verify(result):
                raise VerificationError(f"XLSX preflight comparison failed for {name}")
            if iteration >= warmups:
                raw[name].append(elapsed)
    baseline_p95 = nearest_rank(raw["iterparse"], 95)
    return {
        name: {
            "samples_ns": times,
            "p50_ns": nearest_rank(times, 50),
            "p95_ns": nearest_rank(times, 95),
            "p95_ratio_to_iterparse": nearest_rank(times, 95) / baseline_p95,
        }
        for name, times in raw.items()
    }


def _compare_size(label: str, size: int, samples: int, warmups: int) -> list[dict]:
    original = _rows(size)
    data = _fixture(original)
    if not _matches(data, original):
        raise VerificationError("Generated XLSX does not match the fixture oracle")

    variants = {
        "iterparse": _iterparse_preflight,
        "streamed_target": xlsx._check_merge_budget,
    }
    metadata = {
        "size": label,
        "data_rows": size,
        "samples": samples,
        "warmups": warmups,
        "fixture_basis": "logical_source",
        "fixture_sha256": sha256(
            _canonical({"rows": original, "archive": _ARCHIVE, "merge": _MERGE})
        ).hexdigest(),
        "archive_sha256": sha256(data).hexdigest(),
        "oracle_sha256": sha256(
            _canonical({"masked": _rows(size, "{keyset}"), "restored": original})
        ).hexdigest(),
        "archive_bytes": len(data),
    }

    def verify_roundtrip(result: tuple[PseudonymizedFile, bytes]) -> bool:
        protected, recovered = result
        return _matches(protected.data, _rows(size, protected.keyset_id)) and _matches(
            recovered, original
        )

    with TemporaryDirectory(prefix="veilkit-xlsx-preflight-") as directory:
        paths = {name: Path(directory) / f"{name}.sqlite3" for name in _VARIANTS}
        roundtrips = {
            name: partial(
                _roundtrip, data, SQLiteKeysetStore(path, plaintext=True), path
            )
            for name, path in paths.items()
        }
        preflight_samples = _measure_paired(
            variants,
            lambda _: xlsx._check_merge_budget(data),
            lambda result: result is None,
            warmups,
            samples,
        )
        roundtrip_samples = _measure_paired(
            variants,
            lambda name: roundtrips[name](),
            verify_roundtrip,
            warmups,
            samples,
        )
    return [
        {**metadata, "id": "xlsx.preflight", "variants": preflight_samples},
        {**metadata, "id": "xlsx.roundtrip", "variants": roundtrip_samples},
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--small-samples", type=int, default=100)
    parser.add_argument("--large-samples", type=int, default=40)
    parser.add_argument("--warmups", type=int, default=5)
    parser.add_argument("--size", choices=("small", "large"), action="append")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if min(args.small_samples, args.large_samples) < 1 or args.warmups < 0:
        parser.error("Expected positive samples and nonnegative warmups.")

    started = datetime.now(UTC).isoformat()
    counts = {"small": args.small_samples, "large": args.large_samples}
    selected = set(args.size or counts)
    records = [
        record
        for label, size in _SCOPES
        if label in selected
        for record in _compare_size(label, size, counts[label], args.warmups)
    ]
    _dump_report(
        {
            "schema_version": 1,
            "started_at_utc": started,
            "finished_at_utc": datetime.now(UTC).isoformat(),
            "environment": _environment(),
            "clock": "perf_counter_ns",
            "percentile": "nearest_rank",
            "sample_order": "alternating_pairs",
            "seed": _SEED,
            "workloads": records,
        },
        args.out,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
