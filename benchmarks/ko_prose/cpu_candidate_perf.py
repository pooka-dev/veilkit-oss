"""Compare the installed a96cf10 and candidate CPU detectors on fixed inputs."""

import argparse
import errno
import hashlib
import json
import math
import os
import platform
import re
import socket
import statistics
import subprocess
import sys
import time
import tomllib
import zipfile
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from benchmark import DENSE_LINE, KOREAN_LINE, ONE_MIB, PLAIN_LINE, repeat_to

BASE_SOURCE = "a96cf108b06dab45e0419ab0d2abb6546e3fec8d"
RC2_SOURCE = "da40500172f5410915a5a7b45bdba6ced5aedd55"
RC2_WHEEL_SHA = "2173fa05150d4e6ae26194c38965ccab8f889c3908e868d0e364b8a114983a95"
BASE_VERSION = "0.1.1rc1"
RC2_VERSION = "0.1.1rc2"
WARMUP_PAIRS = 2
MEASURED_PAIRS = 30
P95_BUDGET_PCT = 20
MAX_ONE_MINUTE_LOAD = 4.0
LOAD_POLL_SECONDS = 5
REGIONS = ("KR", "US", "UK")
LANGUAGES = ("en", "ko")
COMPARISONS = {
    "a": ("baseline_default", "rc2_default"),
    "b": ("rc2_multi_off", "rc2_multi_on"),
}
PROSE_SPANS = {
    "NAME": "김다온",
    "ORG": "종이별연구소",
    "ADDRESS": "서울시 성북구 달빛길 45",
}
MIXED_EMAIL = "mixed@example.test"
MIXED_BLOCK = PLAIN_LINE * 3 + KOREAN_LINE + f"Contact {MIXED_EMAIL} for a copy.\n"
FIXTURES = {
    "ascii_1mib_clear": (PLAIN_LINE, ONE_MIB, {}, {}),
    "korean_mixed_1mib": (MIXED_BLOCK, ONE_MIB, {"EMAIL": MIXED_EMAIL}, PROSE_SPANS),
    "ascii_1mib_dense_email": (
        DENSE_LINE,
        ONE_MIB,
        {"EMAIL": "audit.01@example.test"},
        {},
    ),
    "korean_10000_chars": (KOREAN_LINE, 10_000, {}, PROSE_SPANS),
}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def get_fixture(name):
    block, size, _, _ = FIXTURES[name]
    if name == "ascii_1mib_clear":
        return repeat_to(block, size)
    unit_size = len(block) if name == "korean_10000_chars" else len(block.encode())
    blocks, padding = divmod(size, unit_size)
    return block * blocks + " " * padding


def span_digest(spans):
    return sha256(json.dumps(spans, separators=(",", ":")).encode())


def expected_manifest(name):
    block, size, core, prose = FIXTURES[name]
    chars = len(block)
    unit_size = chars if name == "korean_10000_chars" else len(block.encode())
    entries = {}
    for mode, values in (("off", core), ("on", core | prose)):
        spans_in_block = sorted(
            (block.index(value), block.index(value) + len(value), kind)
            for kind, value in values.items()
        )
        spans = [
            (start + index * chars, stop + index * chars, kind)
            for index in range(size // unit_size)
            for start, stop, kind in spans_in_block
        ]
        entries[mode] = {
            "spans": len(spans),
            "by_kind": dict(Counter(kind for _, _, kind in spans)),
            "sha256": span_digest(spans),
        }
    fixture = get_fixture(name)
    encoded = fixture.encode()
    actual_size = len(fixture) if name == "korean_10000_chars" else len(encoded)
    if actual_size != size:
        raise ValueError(f"Wrong size for {name}")
    return {
        "bytes": len(encoded),
        "chars": len(fixture),
        "input_sha256": sha256(encoded),
        "expected": entries,
    }


def load_average():
    if hasattr(os, "getloadavg"):
        return list(os.getloadavg())
    return None


def load_observation():
    return {"utc": datetime.now(UTC).isoformat(), "load_average": load_average()}


def above_load_limit(observation):
    load = observation["load_average"]
    return load is not None and load[0] > MAX_ONE_MINUTE_LOAD


def window_closed(observation, deadline):
    return (
        deadline is not None and datetime.fromisoformat(observation["utc"]) >= deadline
    )


def wait_for_quiet_host(pauses, deadline):
    observation = load_observation()
    if window_closed(observation, deadline) or not above_load_limit(observation):
        return observation
    print(
        f"Waiting for one-minute load <= {MAX_ONE_MINUTE_LOAD} "
        f"(currently {observation['load_average'][0]:.2f})",
        file=sys.stderr,
    )
    first = observation
    highest = observation["load_average"][0]
    while above_load_limit(observation) and not window_closed(observation, deadline):
        highest = max(highest, observation["load_average"][0])
        time.sleep(LOAD_POLL_SECONDS)
        observation = load_observation()
    pauses.append({"start": first, "end": observation, "max_one_minute_load": highest})
    return observation


def offline_evidence(description):
    if sys.platform == "darwin":
        if description:
            raise ValueError("Run the macOS benchmark under a network-denied sandbox")
        with socket.socket() as client:
            client.settimeout(0.5)
            try:
                client.connect(("127.0.0.1", 9))
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EPERM):
                    return f"IPv4 loopback connect denied with errno {error.errno}"
        raise ValueError("Run under sandbox-exec with (deny network*)")
    if not description:
        raise ValueError("Use --offline-evidence to record the OS network isolation")
    return description


def peak_rss_reader():
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("page_fault_count", wintypes.DWORD),
                ("peak_working_set_size", ctypes.c_size_t),
                ("working_set_size", ctypes.c_size_t),
                ("quota_peak_paged_pool_usage", ctypes.c_size_t),
                ("quota_paged_pool_usage", ctypes.c_size_t),
                ("quota_peak_non_paged_pool_usage", ctypes.c_size_t),
                ("quota_non_paged_pool_usage", ctypes.c_size_t),
                ("pagefile_usage", ctypes.c_size_t),
                ("peak_pagefile_usage", ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.K32GetProcessMemoryInfo.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(ProcessMemoryCounters),
            wintypes.DWORD,
        )
        kernel.K32GetProcessMemoryInfo.restype = wintypes.BOOL

        def read():
            counters = ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            if not kernel.K32GetProcessMemoryInfo(
                kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            return counters.peak_working_set_size

        return read

    import resource

    unit = 1 if sys.platform == "darwin" else 1024
    return lambda: resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * unit


def elapsed_ms(start):
    return (time.perf_counter_ns() - start) / 1e6


def worker(*arms):
    start = time.perf_counter_ns()
    from veilkit import DetectionPolicy, detect

    policies = {}
    for arm in arms:
        policies[arm] = (
            None
            if arm.endswith("_default")
            else DetectionPolicy(
                regions=REGIONS, languages=LANGUAGES, korean_prose=arm.endswith("_on")
            )
        )
    print(json.dumps({"initialization_ms": elapsed_ms(start)}), flush=True)
    read_peak_rss = peak_rss_reader()
    text = ""
    for line in sys.stdin:
        request = json.loads(line)
        if "workload" in request:
            text = get_fixture(request["workload"])
            response = {"input_sha256": sha256(text.encode())}
        else:
            policy = policies[request["arm"]]
            cpu_start = time.process_time_ns()
            start = time.perf_counter_ns()
            matches = detect(text, policy=policy)
            response = {
                "request_ms": elapsed_ms(start),
                "request_cpu_ms": (time.process_time_ns() - cpu_start) / 1e6,
            }
            if request["cold"]:
                response["peak_rss_bytes"] = read_peak_rss()
            spans = [(match.start, match.end, match.kind) for match in matches]
            response.update(spans=len(spans), output_sha256=span_digest(spans))
            del matches, spans
        print(json.dumps(response, separators=(",", ":")), flush=True)


def read_message(process):
    line = process.stdout.readline()
    if not line:
        raise RuntimeError("Benchmark worker exited without a response")
    return json.loads(line)


def request(process, **message):
    process.stdin.write(json.dumps(message) + "\n")
    process.stdin.flush()
    return read_message(process)


@contextmanager
def session(python, *arms):
    command = [python, "-E", "-s", __file__, "--worker", *arms]
    started = time.perf_counter_ns()
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as process:
        try:
            ready = read_message(process)
            ready["cold_start_ms"] = elapsed_ms(started)
            yield process, ready
        finally:
            process.stdin.close()
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command)


def load_fixture(process, name, manifest):
    if request(process, workload=name)["input_sha256"] != manifest["input_sha256"]:
        raise ValueError(f"Fixture SHA-256 mismatch for {name}")


def measure(process, arm, manifest, *, cold):
    result = request(process, arm=arm, cold=cold)
    expected = manifest["expected"]["on" if arm.endswith("_on") else "off"]
    if (result["spans"], result["output_sha256"]) != (
        expected["spans"],
        expected["sha256"],
    ):
        raise ValueError(f"Output differs from expected spans for {arm}: {result}")
    return result


def pairs(arms, sample, runs, reverse, *, workload, phase, deadline, smoke):
    groups = {"warmups": [], "measured": [], "excluded": [], "load_pauses": []}
    for index in range(WARMUP_PAIRS + runs):
        order = arms[::-1] if (index + reverse) % 2 else arms
        while True:
            start = (
                load_observation()
                if smoke
                else wait_for_quiet_host(groups["load_pauses"], deadline)
            )
            if window_closed(start, deadline):
                return groups | {"complete": False, "window_closed": start}
            pair = {
                "order": order,
                "start": start,
                "samples": {arm: sample(arm) for arm in order},
                "end": load_observation(),
            }
            if window_closed(pair["end"], deadline):
                groups["excluded"].append(pair | {"reason": "window_closed"})
                return groups | {"complete": False, "window_closed": pair["end"]}
            if smoke or not above_load_limit(pair["end"]):
                break
            groups["excluded"].append(pair | {"reason": "host_load"})
            print(
                f"Excluded {phase} {workload} pair {index + 1} for host load",
                file=sys.stderr,
            )
        group = "warmups" if index < WARMUP_PAIRS else "measured"
        groups[group].append(pair)
    print(
        f"{phase} {workload} {' / '.join(arms)}: {runs} pairs verified", file=sys.stderr
    )
    return groups | {"complete": True}


def cold_pairs(pythons, arms, name, manifest, runs, reverse, deadline, smoke):
    def sample(arm):
        with session(pythons[arm], arm) as (process, ready):
            load_fixture(process, name, manifest)
            return ready | measure(process, arm, manifest, cold=True)

    return pairs(
        arms,
        sample,
        runs,
        reverse,
        workload=name,
        phase="cold",
        deadline=deadline,
        smoke=smoke,
    )


def warm_pairs(pythons, arms, name, manifest, runs, reverse, deadline, smoke):
    with ExitStack() as stack:
        if pythons[arms[0]] == pythons[arms[1]]:
            process, _ = stack.enter_context(session(pythons[arms[0]], *arms))
            workers = dict.fromkeys(arms, process)
        else:
            workers = {
                arm: stack.enter_context(session(pythons[arm], arm))[0] for arm in arms
            }
        for process in set(workers.values()):
            load_fixture(process, name, manifest)

        def sample(arm):
            return measure(workers[arm], arm, manifest, cold=False)

        return pairs(
            arms,
            sample,
            runs,
            reverse,
            workload=name,
            phase="warm",
            deadline=deadline,
            smoke=smoke,
        )


def check_wheel_source(wheel, source, version):
    root = Path(__file__).resolve().parents[2]
    tree = f"{source}:packages/veilkit/src"
    listing = subprocess.check_output(
        ["git", "ls-tree", "-r", "-z", tree, "veilkit"], cwd=root
    )
    expected = {}
    for entry in listing.split(b"\0"):
        if entry:
            metadata, name = entry.split(b"\t", 1)
            expected[name.decode()] = metadata.split()[2].decode()
    manifest = subprocess.check_output(
        ["git", "show", f"{source}:packages/veilkit/pyproject.toml"], cwd=root
    )
    if tomllib.loads(manifest.decode())["project"]["version"] != version:
        raise ValueError("Expected version does not match the source manifest")
    actual = {}
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            if name.startswith("veilkit/") and not name.endswith("/"):
                data = archive.read(name)
                actual[name] = hashlib.sha1(
                    f"blob {len(data)}\0".encode() + data
                ).hexdigest()
    if not expected or actual != expected:
        raise ValueError(f"Wheel package payload differs from source {source}")


def audit_install(python, wheel, source, version):
    probe = (
        "import importlib.metadata as m, json, sys, sysconfig;"
        "print(json.dumps({'deps': sorted((d.metadata['Name'], d.version) "
        "for d in m.distributions()), 'site': sysconfig.get_path('purelib'), "
        "'version': sys.version, 'base': sys._base_executable, "
        "'implementation': sys.implementation.name, 'debug': hasattr(sys, 'gettotalrefcount')}))"
    )
    info = json.loads(subprocess.check_output([python, "-I", "-c", probe]))
    if info["deps"] != [["veilkit", version]]:
        raise ValueError(f"Expected a clean core-only VeilKit {version} install")
    site = Path(info.pop("site"))
    with zipfile.ZipFile(wheel) as archive:
        names = {
            n
            for n in archive.namelist()
            if n.startswith("veilkit/") and not n.endswith("/")
        }
        installed = {
            file.relative_to(site).as_posix()
            for file in (site / "veilkit").rglob("*")
            if file.is_file() and "__pycache__" not in file.parts
        }
        if not names or names != installed:
            raise ValueError(f"Installed package files do not match {wheel.name}")
        if any((site / name).read_bytes() != archive.read(name) for name in names):
            raise ValueError(f"Installed package bytes do not match {wheel.name}")
    return info | {
        "source_sha": source,
        "wheel": wheel.name,
        "wheel_sha256": sha256(wheel.read_bytes()),
        "verified_package_files": len(names),
    }


def nearest_rank(values, quantile):
    return sorted(values)[math.ceil(len(values) * quantile) - 1]


def stats(values):
    return {
        "min": min(values),
        "p50": statistics.median(values),
        "p95": nearest_rank(values, 0.95),
        "max": max(values),
    }


def summarize(name, arms, cold, warm):
    summary = {}
    for arm in arms:
        cold_samples = [p["samples"][arm] for p in cold["measured"]]
        warm_samples = [p["samples"][arm] for p in warm["measured"]]
        summary[arm] = {
            "cold_start_ms": stats([s["cold_start_ms"] for s in cold_samples]),
            "initialization_ms": stats([s["initialization_ms"] for s in cold_samples]),
            "first_request_ms": stats([s["request_ms"] for s in cold_samples]),
            "cold_peak_rss_bytes_max": max(s["peak_rss_bytes"] for s in cold_samples),
            "warm_ms": stats([s["request_ms"] for s in warm_samples]),
        }
    first, second = arms
    paired_pct = [
        (p["samples"][second]["request_ms"] / p["samples"][first]["request_ms"] - 1)
        * 100
        for p in warm["measured"]
    ]
    p95_change = (
        summary[second]["warm_ms"]["p95"] / summary[first]["warm_ms"]["p95"] - 1
    ) * 100
    return {
        "arms": summary,
        "warm_p95_change_pct": p95_change,
        "warm_paired_change_pct": stats(paired_pct),
        "warm_positive_pairs": sum(value > 0 for value in paired_pct),
        "within_1mib_budget": None
        if name == "korean_10000_chars"
        else p95_change <= P95_BUDGET_PCT,
    }


def run(args):
    network = offline_evidence(args.offline_evidence)
    explicit = args.candidate_source is not None
    source = args.candidate_source if explicit else RC2_SOURCE
    version = args.candidate_version if explicit else RC2_VERSION
    digest = args.candidate_sha256 if explicit else RC2_WHEEL_SHA
    label = "candidate" if explicit else "rc2"
    if sha256(args.candidate_wheel.read_bytes()) != digest:
        raise ValueError("Candidate wheel SHA-256 mismatch")
    if explicit:
        check_wheel_source(args.candidate_wheel, source, version)
        check_wheel_source(args.base_wheel, BASE_SOURCE, BASE_VERSION)
    baseline = audit_install(
        args.base_python, args.base_wheel, BASE_SOURCE, BASE_VERSION
    )
    candidate = audit_install(
        args.candidate_python, args.candidate_wheel, source, version
    )
    base_python = Path(baseline.pop("base")).resolve()
    candidate_python = Path(candidate.pop("base")).resolve()
    if base_python != candidate_python or baseline["version"] != candidate["version"]:
        raise ValueError("Both environments must use the same Python interpreter")
    if candidate["implementation"] != "cpython" or candidate["debug"]:
        raise ValueError("Use a release build of CPython")
    manifest = {name: expected_manifest(name) for name in FIXTURES}
    results = {
        "schema_version": 4 if explicit or args.smoke else 3,
        "started_utc": datetime.now(UTC).isoformat(),
        "host": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu": args.cpu,
            "logical_cpus": os.cpu_count(),
            "network_isolation": network,
            "start_load_average": load_average(),
        },
        "baseline": baseline,
        label: candidate,
        "harness_sha256": sha256(Path(__file__).read_bytes()),
        "cp04_fixture_source_sha256": sha256(
            Path(__file__).with_name("benchmark.py").read_bytes()
        ),
        "configuration": {
            "default_policy": None,
            "multi_policy": {"regions": REGIONS, "languages": LANGUAGES},
            "multi_toggled_field": "korean_prose",
            "warmup_pairs": WARMUP_PAIRS,
            "measured_pairs": args.pairs,
            "smoke": args.smoke,
            "first_pair_reversed": args.reverse,
            "p95_budget_pct": P95_BUDGET_PCT,
            "max_one_minute_load": (
                MAX_ONE_MINUTE_LOAD
                if hasattr(os, "getloadavg") and not args.smoke
                else None
            ),
            "load_poll_seconds": LOAD_POLL_SECONDS,
            "window_start_utc": args.window_start.isoformat()
            if args.window_start
            else None,
            "window_end_utc": args.window_end.isoformat() if args.window_end else None,
        },
        "workloads": manifest,
        "comparisons": {},
    }
    pythons = dict.fromkeys(
        (f"{label}_default", f"{label}_multi_off", f"{label}_multi_on"),
        args.candidate_python,
    )
    pythons["baseline_default"] = args.base_python
    if args.window_start:
        delay = (args.window_start - datetime.now(UTC)).total_seconds()
        if delay > 0:
            time.sleep(delay)
    results["complete"] = measure_comparisons(results, pythons, manifest, args)
    results["host"]["end_load_average"] = load_average()
    results["ended_utc"] = datetime.now(UTC).isoformat()
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(results, output, separators=(",", ":"))
        output.write("\n")


def measure_comparisons(results, pythons, manifest, args):
    # Prioritize the gate and the mixed workload if the measurement window closes.
    order = (
        "korean_mixed_1mib",
        "ascii_1mib_clear",
        "ascii_1mib_dense_email",
        "korean_10000_chars",
    )
    for phase, measure_phase in (("warm", warm_pairs), ("cold", cold_pairs)):
        for comparison in ("b", "a"):
            arms = COMPARISONS[comparison]
            if args.candidate_source:
                arms = tuple(arm.replace("rc2_", "candidate_") for arm in arms)
            records = results["comparisons"].setdefault(comparison, {})
            for name in order:
                record = records.setdefault(name, {})
                groups = measure_phase(
                    pythons,
                    arms,
                    name,
                    manifest[name],
                    args.pairs,
                    args.reverse,
                    args.window_end,
                    args.smoke,
                )
                record[phase] = groups
                if not groups["complete"]:
                    return False
                if phase == "cold":
                    record["summary"] = summarize(name, arms, groups, record["warm"])
                    if args.smoke:
                        record["summary"]["within_1mib_budget"] = None
    return True


def utc_timestamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise argparse.ArgumentTypeError("Include an explicit time-zone offset")
    return stamp.astimezone(UTC)


def main():
    if sys.argv[1:2] == ["--worker"]:
        worker(*sys.argv[2:])
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-python", type=Path, required=True)
    parser.add_argument("--candidate-python", "--rc2-python", type=Path, required=True)
    parser.add_argument("--base-wheel", type=Path, required=True)
    parser.add_argument("--candidate-wheel", "--rc2-wheel", type=Path, required=True)
    parser.add_argument(
        "--candidate-source", help="Full SHA used to build the candidate wheel"
    )
    parser.add_argument(
        "--candidate-version", help="Expected installed Python package version"
    )
    parser.add_argument("--candidate-sha256", help="Expected candidate wheel digest")
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="One measured pair without load screening or a budget verdict",
    )
    parser.add_argument("--cpu", required=True, help="Host CPU model")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--window-start", type=utc_timestamp, help="Earliest pair start (ISO 8601)"
    )
    parser.add_argument(
        "--window-end",
        type=utc_timestamp,
        help="Save partial data at this deadline (ISO 8601)",
    )
    parser.add_argument(
        "--offline-evidence", help="OS isolation evidence on non-macOS hosts"
    )
    parser.add_argument(
        "--reverse", action="store_true", help="Start the pairs with the second arm"
    )
    parser.add_argument(
        "--pairs",
        type=int,
        default=MEASURED_PAIRS,
        help="Measured pairs per comparison/workload/phase (use fewer only for smoke)",
    )
    args = parser.parse_args()
    identity = (args.candidate_source, args.candidate_version, args.candidate_sha256)
    if any(value is not None for value in identity) and (
        not all(identity)
        or not re.fullmatch(r"[0-9a-f]{40}", args.candidate_source)
        or not re.fullmatch(r"[0-9a-f]{64}", args.candidate_sha256)
    ):
        parser.error(
            "Provide the full candidate source SHA, version, and wheel SHA-256 together"
        )
    if args.smoke:
        args.pairs = 1
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    if args.window_start and args.window_end and args.window_start >= args.window_end:
        parser.error("--window-start must precede --window-end")
    if args.output.exists():
        parser.error("--output must be a new path")
    run(args)


if __name__ == "__main__":
    main()
