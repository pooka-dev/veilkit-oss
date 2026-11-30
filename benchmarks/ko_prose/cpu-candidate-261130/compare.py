"""Compare exact baseline and candidate spans on frozen E0 and CP-04 cases."""

import argparse
import hashlib
import json
import runpy
import sys
from dataclasses import replace
from pathlib import Path

import veilkit

E0_SHA256 = "3ea9e25312593d10af2c4aa08ef9e1ed550fb5e6af2a9ad6ca42af632116476f"
CP04_SHA256 = "cb96a5fcc2628739b8c901c0e6b21a3187c6a03e556c6c89837cdd2333234de8"


def verified_bytes(path, checksum):
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == checksum, path
    return data


def checked_spans(matches, source):
    end = 0
    spans = []
    for match in matches:
        assert end <= match.start < match.end <= len(source)
        spans.append([match.kind, match.start, match.end])
        end = match.end
    return spans


def compare(work, stage, name, rows, expected_count):
    path = work / f"baseline-{name}.json"
    results = {}
    for case_id, source, region in rows:
        profiles = {
            "default": None,
            "implicit-policy": veilkit.DetectionPolicy(),
            "regional": veilkit.DetectionPolicy(regions=(region,), languages=("ko", "en")),
            "multi": veilkit.DetectionPolicy(regions=("KR", "US", "UK"), languages=("ko", "en")),
        }
        row = {}
        for profile, policy in profiles.items():
            matches = veilkit.detect(source, policy=policy)
            row[profile] = checked_spans(matches, source)
            if profile == "default":
                assert matches == veilkit.detect_pii(source), (name, case_id)
            if stage == "candidate":
                if policy is not None:
                    explicitly_off = replace(policy, korean_prose=False)
                    assert veilkit.detect(source, policy=explicitly_off) == matches, (
                        name, case_id, profile
                    )
                plan = veilkit.analyze_text(source, policy=policy, policy_version="candidate-smoke")
                assert checked_spans(plan.candidates, source) == row[profile], (
                    name, case_id, profile
                )
        results[str(case_id)] = row

    assert len(results) == expected_count
    if stage == "baseline":
        path.write_text(json.dumps(results, sort_keys=True) + "\n", encoding="utf-8")
    else:
        before = json.loads(path.read_text(encoding="utf-8"))
        assert before.keys() == results.keys()
        for case_id in results:
            assert before[case_id] == results[case_id], (name, case_id)
    print(f"{stage} {name}: {expected_count} cases, four profiles, exact kind/offsets and detect_pii validated")


def check_org(stage):
    source = "별오름재단 자료"
    if stage == "baseline":
        assert "ORG" not in veilkit.PII_KINDS
        try:
            veilkit.DetectionPolicy(kinds={"ORG"})
        except ValueError:
            print("baseline ORG: rejected as a policy kind")
            return
        raise AssertionError("Baseline accepted ORG")

    assert veilkit.DetectionPolicy().korean_prose is False
    assert "ORG" in veilkit.PII_KINDS
    off = veilkit.DetectionPolicy(kinds={"ORG"}, korean_prose=False)
    assert veilkit.detect(source, policy=off) == []
    expected = [veilkit.PiiMatch(0, 5, "ORG")]
    assert veilkit.detect(source, policy=replace(off, korean_prose=True)) == expected
    assert veilkit.detect(source, policy=off, detector=lambda text: expected) == expected
    print("candidate ORG: accepted as a policy kind; built-in matches require opt-in; custom matches accepted with off")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("baseline", "candidate"))
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    work = args.work.resolve()
    source_dir = work / "a96cf10-packages" if args.stage == "baseline" else Path(sys.prefix)
    assert Path(veilkit.__file__).resolve().is_relative_to(source_dir.resolve())

    e0 = verified_bytes(work / "e0" / "corpus.jsonl", E0_SHA256)
    rows = (
        (row["id"], row["text"], row["region"])
        for row in map(json.loads, e0.splitlines())
        if row["split"] == "holdout"
    )
    compare(work, args.stage, "e0", rows, 2160)

    cp04 = Path(__file__).resolve().parents[1] / "cp04"
    parse = runpy.run_path(str(cp04 / "evaluate.py"))["parse"]
    corpus = verified_bytes(cp04 / "corpus.txt", CP04_SHA256).decode("utf-8")
    rows = ((case_id, text, "KR") for case_id, _, text, _, _ in parse(corpus))
    compare(work, args.stage, "cp04", rows, 120)
    check_org(args.stage)


if __name__ == "__main__":
    main()
