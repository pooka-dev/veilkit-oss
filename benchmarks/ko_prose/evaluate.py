"""Replay the frozen E0 evaluator with default, regional, or Korean prose rules."""

import argparse
import hashlib
import json
from pathlib import Path

CORPUS_SHA = "3ea9e25312593d10af2c4aa08ef9e1ed550fb5e6af2a9ad6ca42af632116476f"
EVALUATOR_SHA = "8b731c889770aa355bbb9734f41a56744734c85b5a581dcfab8c9685bfa6c098"
PROFILES = ("default", "region", "multi", "ko-prose-region", "ko-prose-multi", "pos")
APP_REGIONS = ("KR", "US", "UK")


def verified_bytes(path, checksum):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError(f"Unexpected SHA-256 for {path}")
    return data


def configure(e0, profile):
    original = e0["load_tool"]
    if profile in {"default", "region", "pos"}:
        return {
            "default": "veilkit-default",
            "region": "veilkit",
            "pos": "veilkit-pos",
        }[profile]

    def load_tool(name):
        from veilkit import DetectionPolicy, detect

        _, mapping, languages = original("veilkit")
        prose = name.startswith("veilkit-ko-prose-")
        if prose:
            mapping["ORG"] = "ORG"
        options = {"korean_prose": True} if prose else {}

        def call(row):
            regions = APP_REGIONS if name.endswith("-multi") else (row["region"],)
            policy = DetectionPolicy(regions=regions, languages=("ko", "en"), **options)
            return (
                (match.kind, match.start, match.end, None)
                for match in detect(row["text"], policy=policy)
            )

        return call, mapping, languages

    e0["load_tool"] = load_tool
    return f"veilkit-{profile}"


def hits(predicted, negatives):
    return {
        (kind, start, end)
        for kind, start, end in negatives
        if any(left < end and start < right for _, left, right in predicted)
    }


def compare(before, after, records):
    def predictions(path):
        with path.open(encoding="utf-8") as stream:
            return {row["id"]: row for row in map(json.loads, stream)}

    old, new = predictions(before), predictions(after)
    if old.keys() != new.keys():
        raise ValueError("Compared prediction files must cover the same case IDs")
    changes = []
    for row in records:
        case_id = row["id"]
        if case_id not in old:
            continue
        prior, current = old[case_id], new[case_id]
        if "error" in prior or "error" in current:
            changes.append(
                {"id": case_id, "errors": [prior.get("error"), current.get("error")]}
            )
            continue
        expected = set(map(tuple, row["spans"]))
        prior_spans = set(map(tuple, prior["spans"]))
        current_spans = set(map(tuple, current["spans"]))
        added, removed = current_spans - prior_spans, prior_spans - current_spans
        prior_hits = hits(prior["raw_spans"], row["negatives"])
        current_hits = hits(current["raw_spans"], row["negatives"])
        if added or removed or prior_hits != current_hits:
            changes.append(
                {
                    "id": case_id,
                    "language": row["language"],
                    "region": row["region"],
                    "slice": row["slice"],
                    "marked": row["marked"],
                    "new_tp": sorted(added & expected),
                    "lost_tp": sorted(removed & expected),
                    "new_fp": sorted(added - expected),
                    "removed_fp": sorted(removed - expected),
                    "new_confusion_hits": sorted(current_hits - prior_hits),
                    "removed_confusion_hits": sorted(prior_hits - current_hits),
                }
            )
    return changes


def write_json(path, value):
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--e0", type=Path, required=True, help="Frozen E0 Python evaluator"
    )
    parser.add_argument(
        "--corpus", type=Path, required=True, help="Frozen synthetic E0 JSONL"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile", choices=PROFILES, required=True)
    parser.add_argument("--split", choices=("tuning", "holdout"), default="holdout")
    parser.add_argument(
        "--compare", type=Path, help="Baseline predictions JSONL for the same split"
    )
    args = parser.parse_args()

    e0 = {"__name__": "e0_baseline", "__file__": str(args.e0)}
    # Execute the verified bytes so the scored protocol cannot drift between check and load.
    exec(compile(verified_bytes(args.e0, EVALUATOR_SHA), str(args.e0), "exec"), e0)  # noqa: S102
    records = list(
        map(json.loads, verified_bytes(args.corpus, CORPUS_SHA).splitlines())
    )
    e0["verify"](records)
    # The E0 scorer operates on a holdout label. Select a split before adapting it.
    selected = [
        dict(row, split="holdout") for row in records if row["split"] == args.split
    ]
    name = configure(e0, args.profile)
    args.output.mkdir(parents=True, exist_ok=True)
    e0["evaluate"](selected, name, args.output)

    path = args.output / f"{name}.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    report.update(
        split=args.split, corpus_sha256=CORPUS_SHA, evaluator_sha256=EVALUATOR_SHA
    )
    if args.profile.startswith("ko-prose-"):
        for score in report["scores"]:
            prose_scope = score["language"] in ("ko", "mixed") and (
                score["region"] == "KR" or args.profile.endswith("-multi")
            )
            if score["kind"] == "ORG" or (
                score["group"] == "prose" and score["kind"] in ("PERSON", "ADDRESS")
            ):
                score["supported"] = prose_scope
    write_json(path, report)
    if args.compare:
        changes = compare(
            args.compare, args.output / f"{name}-predictions.jsonl", selected
        )
        write_json(args.output / f"{name}-changes.json", changes)
    print(f"{args.split}: {report['completed']}/{report['attempted']} scored; {path}")


if __name__ == "__main__":
    main()
