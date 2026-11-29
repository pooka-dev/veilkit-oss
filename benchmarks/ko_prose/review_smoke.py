"""Check approved Korean prose ranges on the combined 010 and 011 wheel."""

from pathlib import Path
from tempfile import TemporaryDirectory

from veilkit import (
    DetectionPolicy,
    PiiMatch,
    SQLiteKeysetStore,
    analyze_text,
    apply_text_review,
    approve_text_review,
    detect,
    unveil,
    veil,
)


def check(store, token_mode):
    previous = veil("prior@example.test", store)
    source = (
        f"e\u0301 📝 김다온님 {previous.text} 박새봄 팀장. "
        "별오름재단 자료. 서울시 성북구 달빛길 42이다. 갑문관"
    )
    policy = DetectionPolicy(regions=("KR", "US", "UK"), korean_prose=True)
    revision = "ko-prose-review-test-v1"

    def span(value, kind):
        start = source.index(value)
        return PiiMatch(start, start + len(value), kind)

    def custom(text):
        assert text == source
        return [span("새봄 팀장", "NAME")]

    expected = [
        (span("김다온", "NAME"), ("builtin",)),
        (span("박새봄 팀장", "NAME"), ("builtin", "custom")),
        (span("별오름재단", "ORG"), ("builtin",)),
        (span("서울시 성북구 달빛길 42", "ADDRESS"), ("builtin",)),
    ]
    assert detect(source, policy=policy, detector=custom) == [
        match for match, _ in expected
    ]
    plan = analyze_text(
        source,
        policy_version=revision,
        policy=policy,
        token_mode=token_mode,
        detector=custom,
    )
    assert [
        (PiiMatch(match.start, match.end, match.kind), match.sources)
        for match in plan.candidates
    ] == expected
    organization = plan.candidates[2]
    approval = approve_text_review(
        source,
        plan,
        policy_version=revision,
        keep=[(organization.start, organization.end)],
        add=[span("갑문관", "ORG")],
    )
    result = apply_text_review(source, approval, store, policy_version=revision)
    assert previous.text in result.text
    assert unveil(result.text, result.keyset_id, store, token_mode=token_mode) == source
    assert [(match.kind, match.decision) for match in result.spans] == [
        ("NAME", "veil"),
        ("NAME", "veil"),
        ("ORG", "keep"),
        ("ADDRESS", "veil"),
        ("ORG", "veil"),
    ]
    assert result.spans[-1].sources == ("manual",)
    for match in result.spans:
        output = result.text[match.output_start : match.output_end]
        if match.decision == "keep":
            assert output == source[match.source_start : match.source_end]
        elif token_mode == "key":
            assert output == f"[[veilkit:{result.keyset_id}:{match.ordinal}]]"
        else:
            assert output == "X" * (match.source_end - match.source_start)
    print(
        f"{token_mode}: {len(plan.candidates)} candidates, {len(result.spans)} reviewed ranges, exact restore"
    )


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        store = SQLiteKeysetStore(Path(directory) / "synthetic.sqlite3", plaintext=True)
        for token_mode in ("key", "length"):
            check(store, token_mode)
