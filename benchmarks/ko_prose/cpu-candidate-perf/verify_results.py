"""Recompute the 018 findings from the three archived macOS JSON files."""

import hashlib
import json
import math
import random
import statistics
from datetime import datetime
from itertools import pairwise
from pathlib import Path

EVIDENCE = Path(__file__).resolve().parent
RAW_DIGESTS = {
    "unscreened/macos-arm64-run1.json": "1c71db18949dab0d445fb40e198f88d571fcac09c68fbab7458e56e9f7b2ed39",
    "macos-arm64-run1.json": "74b365ad8c8910a3e6283dd180982e4dd250bdf0f9c8a2be047f3ed37651ce42",
    "macos-arm64-run2.json": "aaed5dd70019149c2efd75ac7897a2c86852d10a1c6630a5a7c01b5f9042b3a3",
}
BASELINE = (
    "a96cf108b06dab45e0419ab0d2abb6546e3fec8d",
    "acda77eca06f7a0c09b44ef9c14f4f3e01faff26e9cc416c7a0f6c25292c6817",
)
CANDIDATE = (
    "da40500172f5410915a5a7b45bdba6ced5aedd55",
    "2173fa05150d4e6ae26194c38965ccab8f889c3908e868d0e364b8a114983a95",
)
ARMS = {
    "a": ("baseline_default", "rc2_default"),
    "b": ("rc2_multi_off", "rc2_multi_on"),
}
BUDGET = 20
RESAMPLES = 5000
SEED = 261130


def stamp(observation):
    return datetime.fromisoformat(observation["utc"])


def read_raw(relative_path):
    raw = (EVIDENCE / relative_path).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == RAW_DIGESTS[relative_path], relative_path
    return json.loads(raw)


def change(base, candidate):
    return (candidate / base - 1) * 100


def nearest_rank(values, proportion):
    values = sorted(values)
    return values[math.ceil(len(values) * proportion) - 1]


def stats(values):
    return {
        "min": min(values),
        "p50": statistics.median(values),
        "p95": nearest_rank(values, 0.95),
        "max": max(values),
    }


def series(pairs, arm, key):
    return [pair["samples"][arm][key] for pair in pairs]


def paired_series(pairs, arms, key):
    return list(zip(*(series(pairs, arm, key) for arm in arms), strict=True))


def check_phases(record, arms, manifest, config, window):
    intervals = []
    accepted_calls = 0
    for phase in ("cold", "warm"):
        group = record[phase]
        if window:
            assert group["complete"]
        assert len(group["warmups"]) == 2 and len(group["measured"]) == 30
        for index, pair in enumerate(group["warmups"] + group["measured"]):
            order = arms[::-1] if (index + config["first_pair_reversed"]) % 2 else arms
            assert tuple(pair["order"]) == order
            if window:
                start, end = pair["start"], pair["end"]
                assert window[0] <= stamp(start) <= stamp(end) < window[1]
                assert 0 <= start["load_average"][0] <= 4
                assert 0 <= end["load_average"][0] <= 4
                intervals.append((stamp(start), stamp(end)))
            for arm, sample in pair["samples"].items():
                expected = manifest["expected"][
                    "on" if arm == "rc2_multi_on" else "off"
                ]
                assert (sample["spans"], sample["output_sha256"]) == (
                    expected["spans"],
                    expected["sha256"],
                )
                accepted_calls += 1
            assert tuple(pair["samples"]) == order
        if window:
            for pair in group["excluded"]:
                assert pair["reason"] == "host_load"
                assert (
                    pair["start"]["load_average"][0]
                    <= 4
                    < pair["end"]["load_average"][0]
                )
    return accepted_calls, intervals


def check_summaries(name, record, arms):
    cold = record["cold"]["measured"]
    warm = record["warm"]["measured"]
    summary = record["summary"]
    for arm in arms:
        measured = summary["arms"][arm]
        assert measured == {
            "cold_start_ms": stats(series(cold, arm, "cold_start_ms")),
            "initialization_ms": stats(series(cold, arm, "initialization_ms")),
            "first_request_ms": stats(series(cold, arm, "request_ms")),
            "cold_peak_rss_bytes_max": max(series(cold, arm, "peak_rss_bytes")),
            "warm_ms": stats(series(warm, arm, "request_ms")),
        }
    deltas = [change(x, y) for x, y in paired_series(warm, arms, "request_ms")]
    ratio = change(*(summary["arms"][arm]["warm_ms"]["p95"] for arm in arms))
    assert summary["warm_p95_change_pct"] == ratio
    assert summary["warm_paired_change_pct"] == stats(deltas)
    assert summary["warm_positive_pairs"] == sum(delta > 0 for delta in deltas)
    assert summary["within_1mib_budget"] == (
        None if name == "korean_10000_chars" else ratio <= BUDGET
    )
    return ratio


def verify_run(data, *, screened, reverse):
    assert data["schema_version"] == (3 if screened else 1)
    assert data["host"]["machine"] == "arm64"
    assert (
        data["host"]["network_isolation"] == "IPv4 loopback connect denied with errno 1"
    )
    for key, identity in (("baseline", BASELINE), ("rc2", CANDIDATE)):
        assert (data[key]["source_sha"], data[key]["wheel_sha256"]) == identity
    assert data["baseline"]["version"] == data["rc2"]["version"]
    assert data["rc2"]["version"].startswith("3.12.7 ")
    config = data["configuration"]
    assert config["warmup_pairs"] == 2 and config["measured_pairs"] == 30
    assert (
        config["p95_budget_pct"] == BUDGET and config["first_pair_reversed"] == reverse
    )
    assert config["default_policy"] is None
    assert config["multi_policy"] == {
        "regions": ["KR", "US", "UK"],
        "languages": ["en", "ko"],
    }
    assert config["multi_toggled_field"] == "korean_prose"
    window = None
    if screened:
        assert data["complete"] and config["max_one_minute_load"] == 4
        assert config["window_start_utc"] == "2026-11-29T21:08:00+00:00"
        assert config["window_end_utc"] == "2026-11-29T21:22:00+00:00"
        window = tuple(
            datetime.fromisoformat(config[key])
            for key in ("window_start_utc", "window_end_utc")
        )
    checked = 0
    intervals = []
    ratios = {}
    for comparison, arms in ARMS.items():
        records = data["comparisons"][comparison]
        assert set(records) == set(data["workloads"])
        ratios[comparison] = {}
        for name, record in records.items():
            count, observed = check_phases(
                record, arms, data["workloads"][name], config, window
            )
            checked += count
            intervals.extend(observed)
            ratios[comparison][name] = check_summaries(name, record, arms)
    assert checked == 1024
    intervals.sort()
    for (_, end), (next_start, _) in pairwise(intervals):
        assert end <= next_start
    return {"calls_checked": checked, "warm_p95_change_pct": ratios}


def confidence_interval(values):
    return [nearest_rank(values, endpoint) for endpoint in (0.025, 0.975)]


def paired_bootstrap(wall):
    rng = random.Random(SEED)
    p95_ratios = []
    pair_medians = []
    count = len(wall)
    for _ in range(RESAMPLES):
        resample = [wall[rng.randrange(count)] for _ in wall]
        p95_ratios.append(change(*(nearest_rank(x, 0.95) for x in zip(*resample))))
        pair_medians.append(statistics.median(change(x, y) for x, y in resample))
    return {
        "warm_p95_ci_95_pct": confidence_interval(p95_ratios),
        "p_above_20": sum(ratio > BUDGET for ratio in p95_ratios) / RESAMPLES,
        "paired_median_ci_95_pct": confidence_interval(pair_medians),
    }


def mixed_prose(data, *, screened):
    arms = ARMS["b"]
    group = data["comparisons"]["b"]["korean_mixed_1mib"]
    warm = group["warm"]["measured"]
    cold = group["cold"]["measured"]
    wall = paired_series(warm, arms, "request_ms")
    cpu = paired_series(warm, arms, "request_cpu_ms")
    first = paired_series(cold, arms, "request_ms")
    sorted_wall = list(map(sorted, zip(*wall)))
    analysis = {
        "warm_p95_ms": [times[28] for times in sorted_wall],
        "warm_cpu_p95_change_pct": change(*(nearest_rank(x, 0.95) for x in zip(*cpu))),
        "paired_median_change_pct": statistics.median(change(x, y) for x, y in wall),
        "paired_max_change_pct": max(change(x, y) for x, y in wall),
        "first_request_p50_change_pct": change(
            *(statistics.median(x) for x in zip(*first))
        ),
        "first_request_p95_change_pct": change(
            *(nearest_rank(x, 0.95) for x in zip(*first))
        ),
    }
    if screened:
        analysis["warm_p95_sensitivity_pct"] = {
            i: change(*(times[i] for times in sorted_wall)) for i in (27, 28, 29)
        }
        analysis["warm_on_max_ms"] = sorted_wall[1][-1]
        analysis.update(paired_bootstrap(wall))
    else:
        loads = [pair["load_average"][0] for pair in warm]
        load_filtered = [pair for pair in warm if pair["load_average"][0] <= 4]
        analysis |= {
            "start_load_min_max": [min(loads), max(loads)],
            "warm_p95_change_pct_at_start_load_le_4": change(
                *(
                    nearest_rank(series(load_filtered, arm, "request_ms"), 0.95)
                    for arm in arms
                )
            ),
            "start_load_le_4_pairs": len(load_filtered),
            "warm_on_max_ms": sorted_wall[1][-1],
            "all_start_load_max": max(
                pair["load_average"][0]
                for comparison in data["comparisons"].values()
                for workload in comparison.values()
                for phase in ("cold", "warm")
                for pair in workload[phase]["warmups"] + workload[phase]["measured"]
            ),
        }
    return analysis


def main():
    summary = {}
    reference_workloads = None
    for name in RAW_DIGESTS:
        data = read_raw(name)
        if reference_workloads is None:
            reference_workloads = data["workloads"]
        assert data["workloads"] == reference_workloads
        screened = not name.startswith("unscreened/")
        result = verify_run(data, screened=screened, reverse=name.endswith("run2.json"))
        summary[name] = result | {"mixed_prose": mixed_prose(data, screened=screened)}
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
