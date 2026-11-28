"""Run each CPU qualification workload in a fresh, isolated Docker cgroup."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CalledProcessError, TimeoutExpired, run

from .memory_fixtures import LIMIT_BYTES
from .run import _dump_report

_PAGE_ALIGNMENT = 65_536
_BASE_CASES = {
    f"{backend}.{case}": (case, backend, 100_000, 1)
    for case in ("idle", "keys-large", "keys-growth")
    for backend in ("sqlite", "rocksdb")
}
_CASES = {
    **_BASE_CASES,
    "sqlite.xlsx-python": ("xlsx-python", "sqlite", 100_000, 1),
    "rocksdb.xlsx-python": ("xlsx-python", "rocksdb", 100_000, 1),
    "sqlite.xlsx-rust": ("xlsx-rust", "sqlite", 100_000, 1),
    "rocksdb.xlsx-rust": ("xlsx-rust", "rocksdb", 100_000, 1),
    "rocksdb.xlsx-python.2jobs": ("xlsx-python", "rocksdb", 100_000, 2),
    "rocksdb.xlsx-python.3jobs": ("xlsx-python", "rocksdb", 100_000, 3),
    "rocksdb.xlsx-rust.2jobs": ("xlsx-rust", "rocksdb", 100_000, 2),
    "ocr": ("ocr", "rocksdb", 100_000, 1),
    "rocksdb.mixed": ("mixed", "rocksdb", 20_000, 1),
    "rocksdb.loaded-mixed": ("loaded-mixed", "rocksdb", 100_000, 1),
    "rocksdb.loaded-xlsx-rust": ("loaded-xlsx-rust", "rocksdb", 100_000, 1),
    "rocksdb.loaded-mixed-rust": ("loaded-mixed-rust", "rocksdb", 100_000, 1),
    "sqlite.loaded-mixed-rust": ("loaded-mixed-rust", "sqlite", 100_000, 1),
}
_STRESS_CASES = {"rocksdb.xlsx-python.2jobs", "rocksdb.xlsx-python.3jobs"}
_ENTRY = """
python -m benchmarks.memory_budget "$@"
status=$?
if read -r peak < /sys/fs/cgroup/memory.peak; then
    while read -r key value; do
        case "$key" in
            oom) oom=$value ;;
            oom_kill) oom_kill=$value ;;
            max) max_events=$value ;;
        esac
    done < /sys/fs/cgroup/memory.events
    printf '{"event":"cgroup-exit","memory_peak_bytes":%s,"oom":%s,"oom_kill":%s,"max_events":%s}\n' \
        "$peak" "${oom:-0}" "${oom_kill:-0}" "${max_events:-0}"
fi
exit "$status"
"""


def _docker(*args: str, timeout: int = 60, check: bool = True):
    return run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout, check=check
    )


def _run_case(
    name: str, image: str, root: Path, fixtures: Path, timeout: int, cap: int
) -> dict:
    case, backend, rows, workers = _CASES[name]
    container = _docker(
        "create",
        "--cgroupns",
        "private",
        "--network",
        "none",
        "--cpus",
        "2",
        "--memory",
        str(cap),
        "--memory-swap",
        str(cap),
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--mount",
        f"type=bind,source={root / 'benchmarks'},target=/bench/benchmarks,readonly",
        "--mount",
        f"type=bind,source={fixtures},target=/fixtures,readonly",
        "--workdir",
        "/bench",
        image,
        "sh",
        "-c",
        _ENTRY,
        "veilkit-memory",
        case,
        "--backend",
        backend,
        "--rows",
        str(rows),
        "--workers",
        str(workers),
        "--require-envelope",
    ).stdout.strip()
    try:
        try:
            child = _docker("start", "-a", container, timeout=timeout, check=False)
        except TimeoutExpired as error:
            return {
                "id": name,
                "status": "timeout",
                "timeout_seconds": timeout,
                "partial_stdout": (error.stdout or b"").decode(
                    "utf-8", errors="replace"
                ),
                "stderr": (error.stderr or b"").decode("utf-8", errors="replace"),
            }
        state = json.loads(
            _docker("inspect", "--format", "{{json .State}}", container).stdout
        )
        events = [
            json.loads(line)
            for line in child.stdout.splitlines()
            if line.startswith("{")
        ]
        cgroup_exit = next(
            (item for item in reversed(events) if item.get("event") == "cgroup-exit"),
            {},
        )
        result = next(
            (item for item in reversed(events) if item.get("event") == "result"), {}
        )
        envelope = next(
            (item for item in events if item.get("stage") == "python-started"), {}
        ).get("cgroup", {})
        start = next((item for item in events if item.get("event") == "start"), {})
        cap_verified = (
            start.get("limit_verified") is True
            and envelope.get("memory.max") == cap
            and envelope.get("memory.swap.max") == 0
        )
        if state["OOMKilled"] or cgroup_exit.get("oom_kill", 0):
            status = "oom-killed"
        elif (
            cap_verified
            and result.get("verified")
            and state["ExitCode"] == 0
            and 0 < cgroup_exit.get("memory_peak_bytes", 0) <= cap
        ):
            status = "verified"
        else:
            status = "failed"
        return {
            "id": name,
            "status": status,
            "exit_code": state["ExitCode"],
            "docker_oom_killed": state["OOMKilled"],
            "cap_verified": cap_verified,
            "events": events,
            "stderr": child.stderr,
        }
    finally:
        _docker("rm", "--force", container, check=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="veilkit-memory-budget:261128")
    parser.add_argument("--fixtures", required=True, type=Path)
    parser.add_argument("--select", choices=tuple(_CASES), action="append")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--budget-bytes", type=int, default=LIMIT_BYTES)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.timeout < 1 or not args.fixtures.is_dir():
        parser.error("Expected a positive timeout and the synthetic fixture directory.")
    if not _PAGE_ALIGNMENT <= args.budget_bytes <= LIMIT_BYTES:
        parser.error("Expected a budget from 65,536 to 1,000,000,000 bytes.")
    cap = args.budget_bytes // _PAGE_ALIGNMENT * _PAGE_ALIGNMENT
    root = Path(__file__).resolve().parents[1]
    image_id = _docker(
        "image", "inspect", "--format", "{{.Id}}", args.image
    ).stdout.strip()
    server = _docker(
        "info", "--format", "{{.ServerVersion}} {{.CgroupVersion}} {{.Architecture}}"
    ).stdout.strip()
    report = {
        "schema_version": 1,
        "started_utc": datetime.now(UTC).isoformat(),
        "image_id": image_id,
        "docker_server_version_cgroup_arch": server,
        "budget_bytes": args.budget_bytes,
        "cgroup_max_requested_bytes": cap,
        "cpu_quota_cores": 2,
        "swap_bytes": 0,
        "results": [],
    }
    for name in dict.fromkeys(args.select or _CASES):
        try:
            row = _run_case(
                name, image_id, root, args.fixtures.resolve(), args.timeout, cap
            )
        except (CalledProcessError, ValueError) as error:
            row = {
                "id": name,
                "status": "runner-error",
                "error_type": type(error).__name__,
            }
        report["results"].append(row)
        report["finished_utc"] = datetime.now(UTC).isoformat()
        _dump_report(report, args.out)
        print(f"{name} {row['status']}", flush=True)
    return int(
        any(
            item["status"] != "verified"
            and not (item["id"] in _STRESS_CASES and item["status"] == "oom-killed")
            for item in report["results"]
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
