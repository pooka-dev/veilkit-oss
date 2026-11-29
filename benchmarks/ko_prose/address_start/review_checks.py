"""Check original and output coordinates at the public 011 review API."""

from unittest import TestCase

from veilkit import (
    PiiMatch,
    analyze_text,
    apply_text_review,
    approve_text_review,
    unveil,
    veil,
)


def checked_spans(text, ranges):
    offsets = [0]
    for char in text:
        offsets.append(offsets[-1] + (2 if ord(char) > 0xFFFF else 1))
    codepoints = {offset: index for index, offset in enumerate(offsets)}
    encoded = text.encode("utf-16-le")
    previous = 0
    for start, end in ranges:
        assert previous <= start < end <= len(text)
        left, right = offsets[start], offsets[end]
        assert (codepoints[left], codepoints[right]) == (start, end)
        assert len(text[:start].encode("utf-16-le")) == 2 * left
        assert encoded[2 * left : 2 * right].decode("utf-16-le") == text[start:end]
        previous = end


def check_applied(text, result, mode, store):
    checked_spans(text, [(m.source_start, m.source_end) for m in result.spans])
    checked_spans(result.text, [(m.output_start, m.output_end) for m in result.spans])
    source_at = output_at = 0
    for span in result.spans:
        assert (
            result.text[output_at : span.output_start]
            == text[source_at : span.source_start]
        )
        original = text[span.source_start : span.source_end]
        replacement = result.text[span.output_start : span.output_end]
        if span.decision == "keep":
            assert replacement == original and span.ordinal is None
        elif mode == "key":
            assert replacement == f"[[veilkit:{result.keyset_id}:{span.ordinal}]]"
        else:
            assert replacement == "X" * len(original) and span.ordinal is None
        source_at, output_at = span.source_end, span.output_end
    assert result.text[output_at:] == text[source_at:]
    if result.keyset_id is None:
        assert result.text == text
    else:
        assert unveil(result.text, result.keyset_id, store, token_mode=mode) == text


def rejects(message):
    return TestCase().assertRaisesRegex(ValueError, message)


def token_checks(store):
    prior = veil("prior-021@example.test", store)
    prefix = "🧭 e\u0301 나래연결로 624 "
    suffix = "해솜사이리 835-16"
    source = prefix + prior.text + suffix
    left, right = len(prefix), len(prefix) + len(prior.text)
    before = PiiMatch(prefix.index("나래"), left, "ADDRESS")
    after = PiiMatch(right, len(source), "ADDRESS")
    inside = PiiMatch(left + 1, right - 1, "ADDRESS")
    crossing = (
        PiiMatch(left - 1, left + 1, "ADDRESS"),
        PiiMatch(right - 1, right + 1, "ADDRESS"),
    )
    for mode in ("key", "length"):
        revision = f"021/token/{mode}"
        plan = analyze_text(
            source,
            policy_version=revision,
            token_mode=mode,
            detector=lambda _: [before, inside, after],
        )
        assert [(m.start, m.end) for m in plan.candidates] == [
            (before.start, left),
            (right, after.end),
        ]
        approval = approve_text_review(source, plan, policy_version=revision)
        result = apply_text_review(source, approval, store, policy_version=revision)
        assert (
            result.text[result.spans[0].output_end : result.spans[1].output_start]
            == prior.text
        )
        check_applied(source, result, mode, store)
        assert (
            unveil(source, prior.keyset_id, store)
            == prefix + "prior-021@example.test" + suffix
        )

        empty = analyze_text(source, policy_version=revision, token_mode=mode)
        approval = approve_text_review(
            source, empty, policy_version=revision, add=(before, after)
        )
        checked = apply_text_review(source, approval, store, policy_version=revision)
        check_applied(source, checked, mode, store)
        assert all(span.sources == ("manual",) for span in checked.spans)
        for invalid in crossing:
            with rejects("Detector span crosses"):
                analyze_text(
                    source,
                    policy_version=revision,
                    detector=lambda _, match=invalid: [match],
                )
        for invalid in (inside, *crossing):
            with rejects("overlaps an existing"):
                approve_text_review(
                    source, empty, policy_version=revision, add=[invalid]
                )
