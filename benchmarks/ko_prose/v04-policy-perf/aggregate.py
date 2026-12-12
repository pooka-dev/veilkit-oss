"""Summarize results.json: per-round p95 ratios and the PERFORMANCE table rows."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROFILES = {"default": "Default", "kr": "KR", "us": "US", "multi": "KR, US and UK"}
WORKLOADS = {
    "ascii_1mib_clear": "1 MiB, no matches",
    "ascii_1mib_late_email": "1 MiB, one late email",
    "ascii_1mib_dense_email": "1 MiB, dense email",
    "korean_10000_chars": "Korean prose fixture, 10,000 characters",
    "ascii_1mib_log": "1 MiB log lines with times and `key=value` pairs",
    "ascii_1mib_csv": "1 MiB CSV rows with dates and amounts",
}
ROUNDS = (1, 2, 3, 4)


def main() -> int:
    args = [arg for arg in sys.argv[1:] if arg != "--supplement-us"]
    supplement = len(args) != len(sys.argv) - 1
    path = Path(args[0]) if args else Path(__file__).with_name("results.json")
    data = json.loads(path.read_text())
    runs = data["supplement_us"]["runs"] if supplement else data["runs"]
    profiles = {"us": "US"} if supplement else PROFILES
    for name, run in runs.items():
        expected = "DetectionPolicy" if name.startswith("v030-") else "Policy"
        if run["policy_api"] != expected:
            raise SystemExit(f"{name} measured {run['policy_api']}, not {expected}")
    worst = 0.0
    rows = []
    for workload, label in WORKLOADS.items():
        for profile, title in profiles.items():
            data = {
                (version, number): runs[f"{version}-{profile}-{number}"]["workloads"][workload]
                for version in ("v030", "v04")
                for number in ROUNDS
            }
            pairs = [
                data["v04", n]["warm_ms_p95"] / data["v030", n]["warm_ms_p95"] for n in ROUNDS
            ]
            p50 = {v: sum(data[v, n]["warm_ms_p50"] for n in ROUNDS) / len(ROUNDS) for v in ("v030", "v04")}
            p95 = {v: max(data[v, n]["warm_ms_p95"] for n in ROUNDS) for v in ("v030", "v04")}
            ratio = p95["v04"] / p95["v030"]
            worst = max(worst, ratio, *pairs)
            print(
                f"{profile:8s} {workload:24s} table {ratio:.3f} pairs "
                + " ".join(f"{value:.3f}" for value in pairs)
            )
            rows.append(
                f"| {label} | {title} | {p50['v030']:.2f} / {p95['v030']:.2f} ms "
                f"| {p50['v04']:.2f} / {p95['v04']:.2f} ms | {ratio:.2f} |"
            )
    print(f"highest ratio {worst:.3f}")
    print("\n".join(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
