"""Verify the archived 011 round-five proposal path on public fixtures."""

import argparse
import hashlib
import json
from pathlib import Path

import veilkit
from veilkit._detection import _TOKEN

from ..generalization.round4_policy import Round4Candidate
from ..generalization.round5_policy import PROFILE, Round5Candidate
from .review import review_plan

PUBLIC_INPUTS = (
    (
        "public-places",
        "서울역에서 안내를 받았다. 장소는 동그라미공원에서 보자고 했다. "
        "주소는 서울역길 19이고, 담당자 하노을 님이 확인했다.",
    ),
    (
        "public-and-protected",
        "국민건강보험공단 충주지사에서 민원을 받았다.\r\n"
        "Courier: Saebit Express\r\n문서번호 주택과-20817\r\n"
        "From: Dr. Jaeho Ma\r\n🧭 [[veilkit:feed0220feed0220feed0220feed0220:1]] review@example.test",
    ),
)
TOKEN_MODES = ("key", "length")


def _record(value):
    return (json.dumps(value, separators=(",", ":")) + "\n").encode()


def smoke(bundle):
    reference = Round4Candidate(bundle)
    candidate = Round5Candidate(bundle)
    if candidate.off != veilkit.DetectionPolicy(regions=("KR", "US", "UK")):
        raise ValueError("Candidate policy differs from the common LOCK policy")
    digest = hashlib.sha256()
    changes = 0
    for case, text in PUBLIC_INPUTS:
        tokens = [token.span() for token in _TOKEN.finditer(text)]
        for mode in TOKEN_MODES:
            args = dict(policy_version=f"024-r5/{PROFILE}/{mode}", token_mode=mode)
            previous = review_plan(reference, text, **args).candidates
            current = review_plan(candidate, text, **args).candidates
            offset = 0
            for span in current:
                if not offset <= span.start < span.end <= len(text):
                    raise ValueError("Smoke plan has invalid offsets")
                if any(span.start < end and start < span.end for start, end in tokens):
                    raise ValueError("Smoke plan intersects an existing token")
                offset = span.end
            old_builtins = [span for span in previous if span.sources == ("builtin",)]
            new_builtins = [span for span in current if span.sources == ("builtin",)]
            if old_builtins != new_builtins:
                raise ValueError("Round five changed a builtin span")
            changes += previous != current
            payload = [(m.start, m.end, m.kind, m.sources) for m in current]
            digest.update(_record([case, mode, payload]))
    if not changes:
        raise ValueError("Smoke fixtures did not exercise round five")
    return {
        "candidate": PROFILE,
        "changed_plans": changes,
        "inputs_sha256": hashlib.sha256(_record([PUBLIC_INPUTS, TOKEN_MODES])).hexdigest(),
        "plans_sha256": digest.hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--veilkit-root", type=Path, required=True)
    args = parser.parse_args()
    if not Path(veilkit.__file__).resolve().is_relative_to(args.veilkit_root.resolve()):
        parser.error("VeilKit did not import from the selected locked source")
    print(json.dumps(smoke(args.bundle), sort_keys=True))


if __name__ == "__main__":
    main()
