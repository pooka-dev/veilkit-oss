"""Write synthetic six-field policies and verify them on an installed candidate."""

import argparse
import hashlib
import json
import pickle
import sys
from pathlib import Path

import veilkit

FIELDS = ("regions", "languages", "word_level", "kinds", "numbers", "sensitive_fields")
SOURCE = "별오름재단 a@example.test 자료 42"
PROTOCOLS = range(6)


def policies():
    return (
        veilkit.DetectionPolicy(),
        veilkit.DetectionPolicy(("EU", "KR"), ("ko",), "low", ("EMAIL", "NUMBER"), True, False),
    )


def spans(matches):
    return [[match.kind, match.start, match.end] for match in matches]


def generate(work):
    baseline = []
    for index, policy in enumerate(policies()):
        for protocol in PROTOCOLS:
            (work / f"policy-{index}-{protocol}.pickle").write_bytes(pickle.dumps(policy, protocol))
        baseline.append(spans(veilkit.detect(SOURCE, policy=policy)))
    (work / "legacy-pickle-baseline.json").write_text(json.dumps(baseline), encoding="utf-8")


def verify(work):
    baseline = json.loads((work / "legacy-pickle-baseline.json").read_text(encoding="utf-8"))
    expected_digest = hashlib.sha256(SOURCE.encode()).hexdigest()
    for index, expected in enumerate(policies()):
        for protocol in PROTOCOLS:
            # Read only the synthetic files emitted by generate().
            payload = (work / f"policy-{index}-{protocol}.pickle").read_bytes()
            policy = pickle.loads(payload)
            assert [getattr(policy, name) for name in FIELDS] == [getattr(expected, name) for name in FIELDS]
            assert policy.korean_prose is False and policy == expected and hash(policy) == hash(expected)
            assert spans(veilkit.detect(SOURCE, policy=policy)) == baseline[index]
            for mode in ("key", "length"):
                options = {"policy_version": "legacy-pickle-smoke", "token_mode": mode}
                review = veilkit.analyze_text(SOURCE, policy=policy, **options)
                assert review == veilkit.analyze_text(SOURCE, policy=expected, **options)
                assert review.input_sha256 == expected_digest
                assert spans(review.candidates) == baseline[index]
    print(f"{sys.version.split()[0]}: 12 legacy pickles, 12 detection and 24 review plans matched")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("baseline", "candidate"))
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    work = args.work.resolve()
    source_dir = work / "2c1c5c5-packages" if args.stage == "baseline" else Path(sys.prefix)
    assert Path(veilkit.__file__).resolve().is_relative_to(source_dir.resolve())
    if args.stage == "baseline":
        generate(work)
    else:
        verify(work)


if __name__ == "__main__":
    main()
