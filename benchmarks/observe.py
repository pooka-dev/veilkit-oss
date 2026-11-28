"""Sample verified benchmark windows on a fixed UTC schedule."""

import argparse
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep
from typing import TextIO

from veilkit import _detection

from . import workloads
from .run import run_suite


def _source_digests() -> dict[str, str]:
    package = Path(_detection.__file__).parent
    digests = {
        f"veilkit.{source.stem}": sha256(source.read_bytes()).hexdigest()
        for source in sorted(package.glob("*.py"))
    }
    digests[workloads.__name__] = sha256(
        Path(workloads.__file__).read_bytes()
    ).hexdigest()
    return digests


def _append(handle: TextIO, record: dict) -> None:
    handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    handle.flush()


def observe(
    handle: TextIO,
    *,
    deadline: datetime,
    interval: float,
    identifiers: Sequence[str],
    samples: int,
    warmups: int,
) -> int:
    started = datetime.now(UTC)
    if deadline <= started:
        raise ValueError("Deadline must be in the future")
    start_clock = monotonic()
    cadence = timedelta(seconds=interval)
    full_intervals, remainder = divmod(deadline - started, cadence)
    planned = full_intervals + bool(remainder)
    _append(
        handle,
        {
            "event": "start",
            "started_at_utc": started.isoformat(),
            "deadline_at_utc": deadline.isoformat(),
            "interval_seconds": interval,
            "planned_windows": planned,
            "sources": _source_digests(),
            "workload_ids": list(identifiers),
            "samples_per_workload": samples,
            "warmups": warmups,
        },
    )
    slot = windows = failed = 0
    while True:
        now = datetime.now(UTC)
        if now >= deadline:
            break
        scheduled = min(started + slot * cadence, deadline)
        remaining = (scheduled - now).total_seconds()
        if remaining > 0:
            sleep(min(remaining, 5))
            continue

        slot = min(planned - 1, (now - started) // cadence)
        scheduled = started + slot * cadence
        report = run_suite(identifiers, warmups, samples)
        windows += 1
        failed += sum(row["status"] != "ok" for row in report["workloads"])
        _append(
            handle,
            {
                "event": "window",
                "number": windows,
                "slot": slot,
                "scheduled_at_utc": scheduled.isoformat(),
                "lateness_seconds": (now - scheduled).total_seconds(),
                **report,
            },
        )
        slot += 1

    missed = planned - windows
    _append(
        handle,
        {
            "event": "finish",
            "finished_at_utc": datetime.now(UTC).isoformat(),
            "elapsed_seconds": monotonic() - start_clock,
            "planned_windows": planned,
            "windows": windows,
            "missed_windows": missed,
            "failed_or_skipped_workloads": failed,
        },
    )
    return int(bool(failed or missed))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--deadline", required=True, help="UTC ISO 8601 timestamp")
    parser.add_argument("--interval", type=float, default=300)
    parser.add_argument(
        "--workload", action="append", choices=tuple(workloads.WORKLOADS), required=True
    )
    parser.add_argument("--samples", type=int, default=40)
    parser.add_argument("--warmups", type=int, default=4)
    options = parser.parse_args(argv)
    try:
        deadline = datetime.fromisoformat(options.deadline)
        if deadline.utcoffset() is None:
            raise ValueError
    except ValueError:
        parser.error("Supply an ISO 8601 deadline with an explicit UTC offset.")
    if not 1 <= options.interval <= 3600 or options.samples < 1 or options.warmups < 0:
        parser.error(
            "Expected interval 1–3600, positive samples, and nonnegative warmups."
        )
    if deadline <= datetime.now(UTC):
        parser.error("Deadline must be in the future.")
    options.out.parent.mkdir(parents=True, exist_ok=True)
    with options.out.open("x", encoding="utf-8") as handle:
        return observe(
            handle,
            deadline=deadline.astimezone(UTC),
            interval=options.interval,
            identifiers=tuple(dict.fromkeys(options.workload)),
            samples=options.samples,
            warmups=options.warmups,
        )


if __name__ == "__main__":
    raise SystemExit(main())
