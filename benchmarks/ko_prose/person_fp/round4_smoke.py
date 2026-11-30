"""Reproduce the frozen round-four 011 smoke on public inputs."""

import argparse
import hashlib
import json
from pathlib import Path

import veilkit
from veilkit._detection import _TOKEN

from ..generalization.round4_policy import PROFILE, Round4Candidate
from .review import review_plan

PUBLIC_CASES = (
    (
        "review-locality",
        "locality",
        "담당자 김서연도 서초구청에 연락했다.",
        (("PERSON", "김서연"),),
        "서초구청",
    ),
    (
        "review-branch",
        "branch",
        "서초구청 가온정밀과 협약했다.",
        (("ORG", "가온정밀"),),
        "서초구청",
    ),
    (
        "office-and-token",
        "office",
        "서울지방고용노동청이 안내했다. 작성자 설하란 님은 회신했다. "
        "🧭 [[veilkit:feed0220feed0220feed0220feed0220:1]] e\u0301 review@example.test",
        (("PERSON", "설하란"), ("EMAIL", "review@example.test")),
        "서울지방고용노동청",
    ),
)
TOKEN_MODES = ("key", "length")


def public_regressions():
    for case, family, text, protected, office in PUBLIC_CASES:
        start = text.index(office)
        spans = [
            (kind, text.index(value), text.index(value) + len(value))
            for kind, value in protected
        ]
        yield {
            "id": case,
            "family": family,
            "text": text,
            "spans": spans,
            "public": [("PB", start, start + len(office))],
        }


def _record(value):
    return (
        json.dumps(value, ensure_ascii=True, separators=(",", ":")) + "\n"
    ).encode()


def smoke(bundle):
    candidate = Round4Candidate(bundle)
    if candidate.off != veilkit.DetectionPolicy(regions=("KR", "US", "UK")):
        raise ValueError("Candidate policy differs from the common LOCK policy")
    digest = hashlib.sha256()
    for row in public_regressions():
        text = row["text"]
        tokens = [token.span() for token in _TOKEN.finditer(text)]
        for mode in TOKEN_MODES:
            plan = review_plan(
                candidate, text, policy_version=f"024-r4/{PROFILE}/{mode}", token_mode=mode
            )
            previous = 0
            for span in plan.candidates:
                if not previous <= span.start < span.end <= len(text):
                    raise ValueError("Smoke plan has invalid offsets")
                if any(span.start < end and start < span.end for start, end in tokens):
                    raise ValueError("Smoke plan intersects an existing token")
                previous = span.end
            digest.update(
                _record(
                    [
                        row["id"],
                        mode,
                        [
                            (span.start, span.end, span.kind, span.sources)
                            for span in plan.candidates
                        ],
                    ]
                )
            )
    return {
        "candidate": PROFILE,
        "inputs_sha256": hashlib.sha256(_record([PUBLIC_CASES, TOKEN_MODES])).hexdigest(),
        "plans_sha256": digest.hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--veilkit-root", type=Path, required=True)
    args = parser.parse_args()
    if not Path(veilkit.__file__).resolve().is_relative_to(args.veilkit_root.resolve()):
        parser.error("veilkit did not import from the selected locked source")
    print(json.dumps(smoke(args.bundle), sort_keys=True))


if __name__ == "__main__":
    main()
