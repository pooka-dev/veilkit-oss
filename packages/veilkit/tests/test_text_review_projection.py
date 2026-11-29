"""Contracts for projecting an approved text review with caller-owned tokens."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import veilkit

POLICY_VERSION = "synthetic-projection-v1"


def utf16_round_trip(text, start, end):
    encoded = text.encode("utf-16-le")
    utf16_start = len(text[:start].encode("utf-16-le")) // 2
    utf16_end = len(text[:end].encode("utf-16-le")) // 2
    prefix = encoded[: 2 * utf16_start].decode("utf-16-le")
    selected = encoded[2 * utf16_start : 2 * utf16_end].decode("utf-16-le")
    return len(prefix), len(prefix + selected), selected


class TextReviewProjectionTests(unittest.TestCase):
    def test_projects_approved_occurrences_with_exact_source_and_output_ranges(self):
        prefix, email, extra, gap = "👩‍💻 ", "demo@example.org", "나래\r\ne\u0301🙂", " / "
        text = prefix + email + extra + gap + email
        first = len(prefix)
        manual = first + len(email)
        second = manual + len(extra) + len(gap)
        detector = Mock(return_value=[veilkit.PiiMatch(first, first + 1, "NAME")])
        first_token, manual_token = "🔒[EMAIL]", "🧩"
        for token_mode in ("key", "length"):
            with self.subTest(token_mode=token_mode):
                detector.reset_mock()
                plan = veilkit.analyze_text(
                    text, policy_version=POLICY_VERSION, detector=detector, token_mode=token_mode
                )
                approval = veilkit.approve_text_review(
                    text,
                    plan,
                    policy_version=POLICY_VERSION,
                    keep=[(second, len(text))],
                    add=[veilkit.PiiMatch(manual, second - len(gap), "ORG")],
                )
                callback = Mock(side_effect=[first_token, manual_token])
                forbidden = AssertionError("projection tried to create or save VeilKit tokens")
                with (
                    patch("veilkit.review.detect", side_effect=AssertionError("re-detection")),
                    patch("veilkit.review._Pseudonymizer", side_effect=forbidden),
                    patch("veilkit.review._save_text_edits", side_effect=forbidden),
                ):
                    result = veilkit.project_text_review(
                        text, approval, policy_version=POLICY_VERSION, replace=callback
                    )

                detector.assert_called_once_with(text)
                self.assertIsInstance(result, veilkit.TextReviewProjection)
                self.assertEqual(result.text, prefix + first_token + manual_token + gap + email)
                self.assertEqual(
                    callback.call_args_list,
                    [
                        ((email, plan.candidates[0]), {}),
                        ((extra, approval.added[0]), {}),
                    ],
                )
                self.assertEqual(
                    [(s.kind, s.sources, s.decision, s.ordinal) for s in result.spans],
                    [
                        ("EMAIL", ("builtin", "custom"), "veil", None),
                        ("ORG", ("manual",), "veil", None),
                        ("EMAIL", ("builtin",), "keep", None),
                    ],
                )
                output_manual = first + len(first_token)
                output_second = output_manual + len(manual_token) + len(gap)
                source_spans = [
                    (first, manual, email),
                    (manual, second - len(gap), extra),
                    (second, len(text), email),
                ]
                output_spans = [
                    (first, output_manual, first_token),
                    (output_manual, output_second - len(gap), manual_token),
                    (output_second, len(result.text), email),
                ]
                for span, source, output in zip(result.spans, source_spans, output_spans, strict=True):
                    self.assertEqual((span.source_start, span.source_end), source[:2])
                    self.assertEqual((span.output_start, span.output_end), output[:2])
                    self.assertEqual(text[span.source_start : span.source_end], source[2])
                    self.assertEqual(result.text[span.output_start : span.output_end], output[2])
                    self.assertEqual(utf16_round_trip(text, *source[:2]), source)
                    self.assertEqual(utf16_round_trip(result.text, *output[:2]), output)
                self.assertNotIn(email, repr(result))
                self.assertNotIn(first_token, repr(result))

    def test_rejects_overlap_and_projects_adjacent_manual_ranges(self):
        text = "abcd"
        plan = veilkit.analyze_text(text, policy_version=POLICY_VERSION)
        for other_start in (0, 1):
            with self.subTest(other_start=other_start), self.assertRaisesRegex(ValueError, "overlap"):
                veilkit.approve_text_review(
                    text,
                    plan,
                    policy_version=POLICY_VERSION,
                    add=[veilkit.PiiMatch(0, 2, "TERM"), veilkit.PiiMatch(other_start, 2, "TERM")],
                )
        approval = veilkit.approve_text_review(
            text,
            plan,
            policy_version=POLICY_VERSION,
            add=[veilkit.PiiMatch(2, 4, "LAST"), veilkit.PiiMatch(0, 2, "FIRST")],
        )
        callback = Mock(side_effect=["", "Z"])
        result = veilkit.project_text_review(
            text, approval, policy_version=POLICY_VERSION, replace=callback
        )
        self.assertEqual(result.text, "Z")
        self.assertEqual(
            [(s.source_start, s.source_end, s.output_start, s.output_end) for s in result.spans],
            [(0, 2, 0, 0), (2, 4, 0, 1)],
        )

    def test_revalidates_input_policy_and_seals_before_invoking_callback(self):
        text = "demo@example.org"
        plan = veilkit.analyze_text(text, policy_version=POLICY_VERSION)
        approval = veilkit.approve_text_review(text, plan, policy_version=POLICY_VERSION)
        callback = Mock(side_effect=AssertionError("unvalidated replacement"))
        cases = [
            (text, approval, "changed", "policy version has changed"),
            ("fake@example.org", approval, POLICY_VERSION, "input has changed"),
            (
                text,
                replace(approval, plan=replace(plan, token_mode="length")),
                POLICY_VERSION,
                "plan has changed",
            ),
            (
                text,
                replace(approval, kept=frozenset({(0, len(text))})),
                POLICY_VERSION,
                "approval has changed",
            ),
        ]
        for source, approved, version, message in cases:
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(veilkit.TextReviewValidationError, message),
            ):
                veilkit.project_text_review(source, approved, policy_version=version, replace=callback)
        with self.assertRaisesRegex(TypeError, "Expected an Approved"):
            veilkit.project_text_review(text, plan, policy_version=POLICY_VERSION, replace=callback)
        callback.assert_not_called()

    def test_creates_no_store_or_temporary_file_even_if_a_callback_fails(self):
        text = "demo@example.org / test@example.org"
        plan = veilkit.analyze_text(text, policy_version=POLICY_VERSION)
        approval = veilkit.approve_text_review(text, plan, policy_version=POLICY_VERSION)
        failure = ValueError("caller replacement failed")
        with tempfile.TemporaryDirectory() as location:
            directory = Path(location)

            def token(_original, _candidate):
                self.assertEqual(list(directory.iterdir()), [])
                return "[REVIEW]"

            callback = Mock(side_effect=["[REVIEW]", failure])
            with (
                patch.object(tempfile, "tempdir", location),
                patch(
                    "tempfile._get_candidate_names",
                    side_effect=AssertionError("projection tried to create a temporary path"),
                ),
            ):
                result = veilkit.project_text_review(
                    text, approval, policy_version=POLICY_VERSION, replace=token
                )
                self.assertEqual(result.text, "[REVIEW] / [REVIEW]")
                self.assertFalse(hasattr(result, "keyset_id"))
                self.assertEqual(list(directory.iterdir()), [])
                with self.assertRaises(ValueError) as caught:
                    veilkit.project_text_review(
                        text, approval, policy_version=POLICY_VERSION, replace=callback
                    )
                self.assertIs(caught.exception, failure)
                self.assertEqual(callback.call_count, 2)
                self.assertEqual(list(directory.iterdir()), [])

    def test_validates_callback_and_only_calls_it_for_veiled_ranges(self):
        text = "demo@example.org"
        plan = veilkit.analyze_text(text, policy_version=POLICY_VERSION)
        revision = {"policy_version": POLICY_VERSION}
        approval = veilkit.approve_text_review(text, plan, **revision)
        with self.assertRaisesRegex(TypeError, "must return a string"):
            veilkit.project_text_review(text, approval, replace=lambda *_: b"[TOKEN]", **revision)
        with self.assertRaisesRegex(TypeError, "must be callable"):
            veilkit.project_text_review(text, approval, replace=None, **revision)
        kept = veilkit.approve_text_review(text, plan, keep=[(0, len(text))], **revision)
        callback = Mock(side_effect=AssertionError("a kept occurrence was replaced"))
        result = veilkit.project_text_review(text, kept, replace=callback, **revision)
        self.assertEqual(result.text, text)
        self.assertEqual([span.decision for span in result.spans], ["keep"])
        callback.assert_not_called()
