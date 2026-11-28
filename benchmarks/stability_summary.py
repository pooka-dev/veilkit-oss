"""Validate periodic benchmark records and summarize P95 per observed window."""

import argparse
import json
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from statistics import median

from .run import _dump_report, nearest_rank


def summarize(path: Path) -> dict:
    records = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]
    if not records or records[0]["event"] != "start":
        raise ValueError("The observation log must start with setup metadata")
    start, *rest = records
    finish = rest.pop() if rest and rest[-1]["event"] == "finish" else None
    planned = start.get("planned_windows")
    errors: list[str] = []
    begins = datetime.fromisoformat(start["started_at_utc"])
    deadline = datetime.fromisoformat(start["deadline_at_utc"])
    cadence = timedelta(seconds=start["interval_seconds"])
    if cadence <= timedelta(0) or deadline <= begins:
        raise ValueError("Invalid observation schedule in start metadata")
    if planned is not None:
        full, remainder = divmod(deadline - begins, cadence)
        if planned != full + bool(remainder):
            errors.append("Planned window count disagrees with the UTC schedule")
    failed = 0
    starts: list[datetime] = []
    slots: set[int] = set()
    timings: dict[str, list[int]] = defaultdict(list)
    fingerprints: dict[str, tuple[str, str]] = {}
    expected = set(start["workload_ids"])

    for number, record in enumerate(rest, 1):
        if record["event"] != "window" or record["number"] != number:
            raise ValueError("The log contains an unexpected observation record")
        actual = datetime.fromisoformat(record["started_at_utc"])
        starts.append(actual)
        if not begins <= actual < deadline:
            errors.append(f"Window {number} starts outside the observation interval")
        if planned is not None and not {"slot", "scheduled_at_utc"} <= record.keys():
            errors.append(f"Missing schedule fields in window {number}")
        elif "slot" in record:
            slot = record["slot"]
            if slot in slots or (planned is not None and not 0 <= slot < planned):
                errors.append(f"Invalid or duplicate slot {slot}")
            slots.add(slot)
            scheduled = begins + slot * cadence
            if datetime.fromisoformat(record["scheduled_at_utc"]) != scheduled:
                errors.append(f"Window {number} has the wrong scheduled time")
            if not scheduled <= actual < min(scheduled + cadence, deadline):
                errors.append(f"Window {number} starts outside its scheduled slot")

        workloads = record["workloads"]
        if {row["id"] for row in workloads} != expected or len(workloads) != len(
            expected
        ):
            errors.append(f"Unexpected workload list in window {number}")
        for row in workloads:
            identifier = row["id"]
            if row["status"] != "ok":
                failed += 1
                continue
            samples = row["samples_ns"]
            if len(samples) != start["samples_per_workload"] or not samples:
                errors.append(
                    f"Incorrect sample count for {identifier}, window {number}"
                )
                continue
            if row["p95_ns"] != nearest_rank(samples, 95):
                errors.append(f"Incorrect P95 for {identifier}, window {number}")
                continue
            digests = (row["fixture_sha256"], row["oracle_sha256"])
            if fingerprints.setdefault(identifier, digests) != digests:
                errors.append(f"Fixture or oracle changed for {identifier}")
                continue
            timings[identifier].append(row["p95_ns"])

    gaps = [(end - begin).total_seconds() for begin, end in pairwise(starts)]
    if any(gap <= 0 for gap in gaps):
        errors.append("Window start timestamps are out of order")
    if finish:
        if (
            finish["windows"] != len(rest)
            or finish["failed_or_skipped_workloads"] != failed
        ):
            errors.append("Finish counts disagree with observed records")
        if planned is not None and finish["missed_windows"] != planned - len(slots):
            errors.append("Finish missing-slot count disagrees with observed records")
        if datetime.fromisoformat(finish["finished_at_utc"]) < deadline:
            errors.append("Finish record predates the scheduled deadline")
    return {
        "log": path.name,
        "started_at_utc": start["started_at_utc"],
        "deadline_at_utc": start["deadline_at_utc"],
        "finished_at_utc": finish["finished_at_utc"] if finish else None,
        "planned_windows": planned,
        "observed_windows": len(rest),
        "first_window_at_utc": starts[0].isoformat() if starts else None,
        "last_window_at_utc": starts[-1].isoformat() if starts else None,
        "largest_start_gap_seconds": max(gaps, default=None),
        "missed_windows": finish["missed_windows"] if finish else None,
        "failed_or_skipped_workloads": failed,
        "sources": start["sources"],
        "integrity_errors": errors,
        "workloads": {
            identifier: {
                "windows": len(values),
                "fixture_sha256": fingerprints[identifier][0],
                "oracle_sha256": fingerprints[identifier][1],
                "window_p95_min_ns": min(values),
                "window_p95_median_ns": median(values),
                "window_p95_max_ns": max(values),
            }
            for identifier, values in timings.items()
        },
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", type=Path, nargs="+")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--require-finished", action="store_true")
    args = parser.parse_args(argv)
    reports = [summarize(path) for path in args.logs]
    _dump_report({"schema_version": 1, "observations": reports}, args.out)
    return int(
        any(
            report["integrity_errors"]
            or report["failed_or_skipped_workloads"]
            or (
                args.require_finished
                and (not report["finished_at_utc"] or report["missed_windows"])
            )
            for report in reports
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
