"""Blind scoring adapter for frozen 015 candidates (read-only use of the dev worktree)."""

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from benchmarks.ko_prose.generalization.candidates import PROFILES, Candidate
from benchmarks.ko_prose.generalization.compare import checked_spans, overlap

LOCK_SHA = "6b3477c0312428c93698e929e5d74942b118fb7a5a876bf11ecaa625c574e547"
PROSE = ("PERSON", "ORG", "ADDRESS")


def verify(directory):
    lock = (directory / "LOCK").read_bytes()
    if hashlib.sha256(lock).hexdigest() != LOCK_SHA:
        raise SystemExit("LOCK sha mismatch")
    data = {}
    for line in lock.decode().splitlines():
        digest, name = line.split()
        blob = (directory / name).read_bytes()
        if hashlib.sha256(blob).hexdigest() != digest:
            raise SystemExit(f"hash mismatch {name}")
        data[name] = blob
    return data["holdout.jsonl"]


def load(blob):
    rows = [json.loads(line) for line in blob.decode("utf-8").splitlines()]
    for row in rows:
        for span in row["spans"]:
            if row["text"][span["start"] : span["end"]] != span["surface"]:
                raise SystemExit(f"gold surface mismatch {row['id']}")
    return rows


def assess(row, candidate):
    text = row["text"]
    gold = {(s["type"], s["start"], s["end"]) for s in row["spans"] if s["positive"]}
    neg = [s for s in row["spans"] if not s["positive"]]
    try:
        matches = list(candidate(text, "KR"))
    except Exception as error:  # noqa: BLE001
        return {"id": row["id"], "style": row["style"], "error": f"execution:{type(error).__name__}"}
    try:
        predicted = checked_spans(text, matches)
    except (UnicodeError, ValueError):
        return {"id": row["id"], "style": row["style"], "error": "offset"}
    prose = {p for p in predicted if p[0] in PROSE}
    tp, fp, fn = gold & prose, prose - gold, gold - prose
    partial = sorted(g for g in fn if any(g[0] == f[0] and overlap(g, f) for f in fp))
    neg_hits = []
    for s in neg:
        key = (s["type"], s["start"], s["end"])
        any_hit = [p for p in predicted if overlap(key, p)]
        if any_hit:
            neg_hits.append({
                "reason": s["reason"], "type": s["type"], "span": [s["start"], s["end"]],
                "surface": s["surface"],
                "same_type": any(p[0] == s["type"] for p in any_hit),
                "by": sorted(any_hit),
            })
    # FP predictions explained by negative traps vs. unannotated text
    fp_on_neg = sorted(
        f for f in fp if any(overlap(f, (s["type"], s["start"], s["end"])) for s in neg)
    )
    return {
        "id": row["id"], "style": row["style"],
        "tp": sorted(tp), "fp": sorted(fp), "fn": sorted(fn), "partial": partial,
        "fp_on_negative": fp_on_neg,
        "structured": sorted(p for p in predicted if p[0] not in PROSE),
        "negatives": [{"reason": s["reason"], "type": s["type"]} for s in neg],
        "negative_hits": neg_hits,
        "predicted": [[p[0], p[1], p[2], text[p[1]:p[2]]] for p in sorted(predicted, key=lambda x: x[1])],
    }


def ratio(a, b):
    return a / b if b else None


def table(cases):
    out = {}
    for kind in PROSE:
        c = Counter()
        for case in cases:
            if "error" in case:
                continue
            for m in ("tp", "fp", "fn", "partial"):
                c[m] += sum(1 for k, *_ in case[m] if k == kind)
        tp, fp, fn = c["tp"], c["fp"], c["fn"]
        out[kind] = {
            "tp": tp, "fp": fp, "fn": fn, "partial": c["partial"],
            "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn),
            "f1": ratio(2 * tp, 2 * tp + fp + fn),
        }
    return out


def negatives(cases):
    total, hit, same = Counter(), Counter(), Counter()
    for case in cases:
        if "error" in case:
            continue
        for n in case["negatives"]:
            total[n["reason"], n["type"]] += 1
            total[n["reason"], "*"] += 1
        for h in case["negative_hits"]:
            hit[h["reason"], h["type"]] += 1
            hit[h["reason"], "*"] += 1
            if h["same_type"]:
                same[h["reason"], h["type"]] += 1
                same[h["reason"], "*"] += 1
    return {
        f"{r}/{t}": {"total": n, "hits_any_type": hit[r, t], "hits_same_type": same[r, t],
                     "rate_any_type": ratio(hit[r, t], n)}
        for (r, t), n in sorted(total.items())
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--blind", type=Path, required=True)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--profile", choices=PROFILES, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = load(verify(args.blind))
    candidate = Candidate(args.profile, args.bundle)
    cases = [assess(row, candidate) for row in rows]
    styles = defaultdict(list)
    for case in cases:
        styles[case["style"]].append(case)
    report = {
        "profile": args.profile,
        "lock_sha256": LOCK_SHA,
        "cases": len(cases),
        "errors": {c["id"]: c["error"] for c in cases if "error" in c},
        "exact": table(cases),
        "negatives": negatives(cases),
        "fp_on_negative_spans": sum(len(c.get("fp_on_negative", [])) for c in cases),
        "structured_predictions": sum(len(c.get("structured", [])) for c in cases),
        "styles": {s: {"cases": len(g), "exact": table(g), "negatives": negatives(g)} for s, g in sorted(styles.items())},
    }
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / f"{args.profile}-cases.jsonl").open("w", encoding="utf-8") as f:
        for c in cases:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    (args.output / f"{args.profile}-summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(args.profile, len(cases), "cases", len(report["errors"]), "errors", flush=True)
    return int(bool(report["errors"]))


if __name__ == "__main__":
    sys.exit(main())
