"""Measure round-six 10,000-character NER review under 018 load limits."""

import argparse
import json
from functools import partial
from pathlib import Path

from ..cpu_candidate_perf import offline_evidence
from ..generalization.round4_policy import Round4Candidate
from ..generalization.round6_policy import PROFILE, Round6Candidate
from .performance import PB_WORKLOADS, measure
from .round6_smoke import PUBLIC_INPUTS


def _arms(bundle, _text, _quiet_window):
    reference = Round4Candidate(bundle)
    current = Round6Candidate(bundle)
    current.parent.model = reference.parent.model
    return {"off": reference, "on": current}, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--wait-seconds", type=int, default=0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.wait_seconds < 0:
        parser.error("--wait-seconds must be nonnegative")
    block = "부산대학교 교수 명단을 안내합니다.\n" * 8
    block += "\n".join(text for _, text in PUBLIC_INPUTS) + "\n"
    text = (block * (10_000 // len(block))).ljust(10_000)
    network = offline_evidence(None)
    report = measure(
        "B-public",
        PROFILE,
        args.bundle,
        PB_WORKLOADS[0],
        False,
        20,
        args.wait_seconds,
        text=text,
        prepare_arms=partial(_arms, args.bundle),
    )
    report.update(source=args.source, network=network, reference="r4-public-body")
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
