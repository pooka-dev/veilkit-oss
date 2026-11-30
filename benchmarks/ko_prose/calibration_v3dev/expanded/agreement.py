#!/usr/bin/env python3
"""Inter-annotator agreement for the v3-dev calibration set.

Each pair in agreement/ holds the same documents labeled twice in source.txt markup:
the author's labels frozen before comparison, and an independent annotator's labels made
from the plain text and the label guide only.

Usage (run from this directory):
    python3 agreement.py            # print the agreement tables
    python3 agreement.py --write    # rewrite agreement/RESULTS.md
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

import build

HERE = Path(__file__).resolve().parent
DIR = HERE / "agreement"
PAIRS = (
    ("A", "C", "sample_a_by_a.txt", "sample_a_by_c.txt"),
    ("B", "C", "sample_b_by_b.txt", "sample_b_by_c.txt"),
)
KINDS = (("PERSON", "protect"), ("ORG", "protect"), ("ADDRESS", "protect"), ("PB", "preserve"),
         ("CODE", "preserve"), ("EXISTING_TOKEN", "preserve"), ("PERSON", "dont_care"),
         ("ORG_PUBLIC_CONTEXT", "dont_care"))


def _spans(doc):
    return {(s["type"], s["role"], s["start"], s["end"]) for s in doc["spans"]}


def compare(ref_text: str, other_text: str):
    ref = {d["doc_id"]: d for d in build.parse(ref_text)}
    other = {d["doc_id"]: d for d in build.parse(other_text)}
    if set(ref) != set(other):
        raise ValueError(f"document sets differ: {sorted(set(ref) ^ set(other))}")
    for i in ref:
        if ref[i]["text"] != other[i]["text"]:
            raise ValueError(f"{i}: texts differ between annotations")
    exact, overlap, n_ref, n_other = Counter(), Counter(), Counter(), Counter()
    diffs = []
    for i in sorted(ref):
        a, b = _spans(ref[i]), _spans(other[i])
        text = ref[i]["text"]
        for t, r, *_ in a:
            n_ref[(t, r)] += 1
        for t, r, *_ in b:
            n_other[(t, r)] += 1
        for k in a & b:
            exact[k[:2]] += 1
        for k in a:
            if any(o[:2] == k[:2] and o[2] < k[3] and k[2] < o[3] for o in b):
                overlap[k[:2]] += 1
        for k in sorted(a - b, key=lambda k: k[2]):
            diffs.append((i, "ref_only", k[0], k[1], text[k[2]:k[3]]))
        for k in sorted(b - a, key=lambda k: k[2]):
            diffs.append((i, "other_only", k[0], k[1], text[k[2]:k[3]]))
    return {"docs": len(ref), "exact": exact, "overlap": overlap, "ref": n_ref, "other": n_other,
            "diffs": diffs}


def _f1(match, n_a, n_b):
    return 2 * match / (n_a + n_b) if n_a + n_b else 1.0


def render(results) -> str:
    out = ["# 일치도 결과", "",
           "`python3 agreement.py --write`가 생성한다. 손으로 고치지 않는다. 판정은 [ADJUDICATION.md](ADJUDICATION.md)에 있다.",
           "",
           "exact는 유형·역할·범위가 모두 같은 구간이다. overlap은 같은 유형·역할에서 한 글자 이상 겹친 작성자 구간 수다. "
           "F1은 2×일치÷(작성자 수+독립 라벨러 수)다. 둘 다 작성자 수정 전 고정본 기준이다.", ""]
    for (ref_name, other_name, ref_file, other_file), res in results:
        out += [f"## 작성자 {ref_name} 대 독립 라벨러 {other_name} (문서 {res['docs']}건)", "",
                f"`{ref_file}` 대 `{other_file}`", "",
                "| 유형 | 역할 | 작성자 | 라벨러 | exact | exact F1 | overlap | overlap F1 |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
        tot = Counter()
        for k in KINDS:
            a, b, e, o = res["ref"][k], res["other"][k], res["exact"][k], res["overlap"][k]
            tot.update({"a": a, "b": b, "e": e, "o": o})
            if a or b:
                out.append(f"| {k[0]} | {k[1]} | {a} | {b} | {e} | {_f1(e, a, b):.3f} | {o} | {_f1(o, a, b):.3f} |")
        out.append(f"| 전체 | | {tot['a']} | {tot['b']} | {tot['e']} | {_f1(tot['e'], tot['a'], tot['b']):.3f} | "
                   f"{tot['o']} | {_f1(tot['o'], tot['a'], tot['b']):.3f} |")
        out += ["", "<details><summary>불일치 구간 목록</summary>", "",
                "| 문서 | 쪽 | 유형 | 역할 | 구간 |", "| --- | --- | --- | --- | --- |"]
        for doc_id, side, t, r, seg in res["diffs"]:
            who = ref_name if side == "ref_only" else other_name
            seg = seg.replace("\n", "⏎").replace("|", "\\|")
            out.append(f"| {doc_id} | {who}만 | {t} | {r} | {seg} |")
        out += ["", "</details>", ""]
    return "\n".join(out).rstrip("\n") + "\n"


def run():
    results = []
    for pair in PAIRS:
        ref, other = DIR / pair[2], DIR / pair[3]
        if ref.exists() and other.exists():
            results.append((pair, compare(ref.read_text(encoding="utf-8"), other.read_text(encoding="utf-8"))))
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    text = render(run())
    if args.write:
        (DIR / "RESULTS.md").write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
