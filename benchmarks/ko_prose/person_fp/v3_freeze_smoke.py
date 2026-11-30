"""Print the locked candidates' public 011 smoke plan digests."""

import argparse
import hashlib
import json
from pathlib import Path

import veilkit
from veilkit import DetectionPolicy, analyze_text
from veilkit._detection import _TOKEN

ARMS = {
    "RC2-OFF": None,
    "B-public-r3-off": None,
    "B-public-r3-weighted": "weighted",
    "B-public-r3-full": "r3-full",
}
INPUTS = (
    (
        "public-and-person",
        "공개 기관명: 도윤관.\n작성자 도윤관 님이 서명했다.\n전화: 010-1234-5678",
    ),
    (
        "compound-and-token",
        "🧭 작성자 남궁별이 서명했다. [[veilkit:feed0220feed0220feed0220feed0220:1]] e\u0301 review@example.test",
    ),
    ("standalone", "분류표는 내일 공개한다."),
)
TOKEN_MODES = ("key", "length")


def _record(value):
    return (
        json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        + "\n"
    ).encode()


def smoke(profile, bundle):
    policy = DetectionPolicy(regions=("KR", "US", "UK"))
    if profile != "RC2-OFF":
        from benchmarks.ko_prose.generalization.candidates import Candidate
        from benchmarks.ko_prose.person_fp.review import review_plan

        candidate = Candidate("B-public", bundle, fp_reduction=ARMS[profile])
        if candidate.off != policy:
            raise ValueError("Candidate policy differs from common LOCK policy")

    plans = hashlib.sha256()
    for name, text in INPUTS:
        for mode in TOKEN_MODES:
            revision = f"024-v3-freeze/{profile}/{mode}"
            if profile == "RC2-OFF":
                plan = analyze_text(
                    text, policy=policy, policy_version=revision, token_mode=mode
                )
            else:
                plan = review_plan(
                    candidate, text, policy_version=revision, token_mode=mode
                )
            candidates = []
            previous_end = 0
            for match in plan.candidates:
                if not previous_end <= match.start < match.end <= len(text):
                    raise ValueError("Smoke plan has invalid spans")
                if any(
                    match.start < token.end() and match.end > token.start()
                    for token in _TOKEN.finditer(text)
                ):
                    raise ValueError("Smoke plan intersects an existing token")
                candidates.append((match.start, match.end, match.kind, match.sources))
                previous_end = match.end
            plans.update(_record([name, mode, candidates]))
    return {
        "inputs_sha256": hashlib.sha256(_record([INPUTS, TOKEN_MODES])).hexdigest(),
        "plans_sha256": plans.hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True, choices=ARMS)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--veilkit-root", type=Path, required=True)
    args = parser.parse_args()
    if not Path(veilkit.__file__).resolve().is_relative_to(args.veilkit_root.resolve()):
        parser.error("veilkit did not import from the selected locked source")
    if args.candidate != "RC2-OFF" and args.bundle is None:
        parser.error("--bundle is required for a model candidate")
    print(
        json.dumps(
            {"candidate": args.candidate, **smoke(args.candidate, args.bundle)},
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
