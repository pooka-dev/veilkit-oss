"""Measure verified detector latency in a warmed, spawned process pool."""

import argparse
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from datetime import UTC, datetime
from functools import partial
from multiprocessing import get_context
from multiprocessing.synchronize import Barrier
from pathlib import Path
from queue import SimpleQueue
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from typing import Any

from veilkit import PiiMatch, detect_pii

from .run import VerificationError, _dump_report, _environment, nearest_rank
from .workloads import WORKLOADS

_WORKLOAD = "detect.medium"
WorkerResult = tuple[int, list[PiiMatch]]
Receipt = tuple[int, int, Future[WorkerResult]]
_input_text: str
_warmup_barrier: Barrier


def _initialize(fixture: bytes, warmup_barrier: Barrier) -> None:
    global _input_text, _warmup_barrier
    _input_text = fixture.decode("utf-8")
    _warmup_barrier = warmup_barrier


def _detect(warmup: bool = False) -> WorkerResult:
    started_ns = perf_counter_ns()
    spans = detect_pii(_input_text)
    service_ns = perf_counter_ns() - started_ns
    if warmup:
        _warmup_barrier.wait()
    return service_ns, spans


def _record_receipt(
    receipts: SimpleQueue[Receipt], submitted_ns: int, job: Future[WorkerResult]
) -> None:
    receipts.put((submitted_ns, perf_counter_ns(), job))


def run_setting(workers: int, samples: int) -> dict[str, Any]:
    """Submit one fixed-size burst after all workers have warmed."""
    if workers < 1 or samples < 1:
        raise ValueError("Expected positive workers and samples")
    with TemporaryDirectory(prefix="veilkit-process-pressure-") as directory:
        case = WORKLOADS[_WORKLOAD].make_case(Path(directory))

    metadata = {
        "id": _WORKLOAD,
        "workers": workers,
        "warmups": workers,
        "fixture_sha256": case.fixture_sha256,
        "oracle_sha256": case.oracle_sha256,
        "samples_requested": samples,
    }
    ctx = get_context("spawn")
    ready = ctx.Barrier(workers, timeout=30)
    receipts: SimpleQueue[Receipt] = SimpleQueue()
    stage = "startup"
    try:
        startup_started_ns = perf_counter_ns()
        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=ctx,
            initializer=_initialize,
            initargs=(case.fixture, ready),
        ) as pool:
            warmups = [pool.submit(_detect, True) for _ in range(workers)]
            warm_outputs = [result.result()[1] for result in warmups]
            startup_ns = perf_counter_ns() - startup_started_ns
            if any(not case.verify(spans) for spans in warm_outputs):
                raise VerificationError(
                    "Warmup output differs from the synthetic oracle"
                )

            stage = "measurement"
            batch_started_ns = perf_counter_ns()
            for _ in range(samples):
                submitted_ns = perf_counter_ns()
                job = pool.submit(_detect)
                job.add_done_callback(partial(_record_receipt, receipts, submitted_ns))
            arrivals = [receipts.get() for _ in range(samples)]
    except (OSError, RuntimeError, ValueError) as error:
        return {
            **metadata,
            "status": "failed",
            "stage": stage,
            "samples_verified": 0,
            "failures": {type(error).__name__: 1},
        }

    batch_ns = max(received_ns for _, received_ns, _ in arrivals) - batch_started_ns
    service = []
    end_to_end = []
    failures: Counter[str] = Counter()
    for submitted_ns, received_ns, job in arrivals:
        try:
            service_ns, spans = job.result()
        except (OSError, RuntimeError, ValueError) as error:
            failures[type(error).__name__] += 1
            continue
        if not case.verify(spans):
            failures["VerificationError"] += 1
            continue
        service.append(service_ns)
        end_to_end.append(received_ns - submitted_ns)

    if failures:
        return {
            **metadata,
            "status": "failed",
            "stage": stage,
            "samples_verified": len(service),
            "failures": dict(failures),
        }

    return {
        **metadata,
        "status": "ok",
        "samples_verified": samples,
        "startup_ns": startup_ns,
        "batch_wall_ns": batch_ns,
        "throughput_ops_per_second": samples * 1_000_000_000 / batch_ns,
        "service_samples_ns": service,
        "end_to_end_samples_ns": end_to_end,
        "service_p50_ns": nearest_rank(service, 50),
        "service_p95_ns": nearest_rank(service, 95),
        "end_to_end_p95_ns": nearest_rank(end_to_end, 95),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workers", type=int, action="append", help="Process count (repeatable)."
    )
    parser.add_argument("--samples", type=int, default=120)
    parser.add_argument("--out", type=Path, help="JSON output path (default stdout).")
    args = parser.parse_args(argv)
    worker_counts = tuple(dict.fromkeys(args.workers or (1, 2, 4)))
    if args.samples < 1 or any(value < 1 for value in worker_counts):
        parser.error("Expected positive samples and worker counts.")

    started = datetime.now(UTC).isoformat()
    rows = [run_setting(count, args.samples) for count in worker_counts]
    report = {
        "schema_version": 1,
        "started_at_utc": started,
        "finished_at_utc": datetime.now(UTC).isoformat(),
        "environment": _environment(),
        "clock": "perf_counter_ns",
        "percentile": "nearest_rank",
        "concurrency": "process_pool_spawn_fixed_size_burst",
        "service_interval": "worker detect_pii call start to completion",
        "end_to_end_interval": "parent submission to parent future callback on receipt",
        "startup_interval": "pool creation through receipt of one warmup per worker",
        "fixture_transport": "UTF-8 fixture bytes passed to each spawn initializer and "
        "decoded once per worker. Measured jobs send no fixture bytes.",
        "result_transport": "Full detected spans cross back to the parent for every job. "
        "Exact oracle verification runs outside the measurement intervals.",
        "workloads": rows,
    }
    _dump_report(report, args.out)
    return int(any(row["status"] != "ok" for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
