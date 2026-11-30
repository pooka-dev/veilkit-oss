"""Run a benchmark candidate through the 011 text-review entry point."""

from veilkit import PiiMatch, analyze_text, detect


def review_plan(candidate, text, *, policy_version, token_mode="key"):
    builtins = set(detect(text, policy=candidate.off))
    extras = [match for match in candidate(text) if match not in builtins]
    plan = analyze_text(
        text,
        policy_version=policy_version,
        policy=candidate.off,
        token_mode=token_mode,
        detector=lambda _: extras,
    )
    if any(
        ("builtin",) != match.sources
        for match in plan.candidates
        if PiiMatch(match.start, match.end, match.kind) in builtins
    ):
        raise ValueError("Unexpected builtin candidate provenance")
    return plan
