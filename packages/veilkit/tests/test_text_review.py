"""Verify planned text edits against the actual output and keyset writes."""

import unittest
from dataclasses import replace
from enum import Enum
from unittest.mock import Mock, patch

from veilkit import (
    Policy,
    Match,
    analyze_text,
    apply_text_review,
    approve_text_review,
    detect,
    unveil,
    veil,
)

POLICY_VERSION = "synthetic-rules-v1"


class TestStore:
    def __init__(self):
        self.saved = {}

    def _save(self, keyset_id, originals):
        self.saved[keyset_id] = dict(enumerate(originals, start=1))

    def _load(self, keyset_id):
        return {str(index): value for index, value in self.saved[keyset_id].items()}


def utf16_range(text, start, end):
    bounds = [len(text[:index].encode("utf-16-le")) for index in (start, end)]
    return text.encode("utf-16-le")[slice(*bounds)].decode("utf-16-le")


class TextReviewTests(unittest.TestCase):
    def test_occurrence_decisions_with_exact_unicode_source_and_output_ranges(self):
        email = "demo@example.org"
        manual = "나래\r\ne\u0301🙂"
        text = f"👩‍💻 {email}{manual} / {email} / {email}"
        first = text.index(email)
        manual_start = first + len(email)
        second = text.index(email, manual_start)
        third = text.index(email, second + len(email))
        detector = Mock(return_value=[Match(first, first + len(email), "EMAIL")])
        for token_mode in ("key", "length"):
            with self.subTest(token_mode=token_mode):
                store = TestStore()
                detector.reset_mock()
                plan = analyze_text(
                    text, policy_version=POLICY_VERSION, token_mode=token_mode, detector=detector
                )
                self.assertEqual(
                    [(m.start, m.end, m.kind) for m in plan.candidates],
                    [(m.start, m.end, m.kind) for m in detect(text)],
                )
                self.assertEqual(plan.candidates[0].sources, ("builtin", "custom"))
                self.assertEqual(plan.candidates[1].sources, ("builtin",))
                approval = approve_text_review(
                    text,
                    plan,
                    policy_version=POLICY_VERSION,
                    keep=[(second, second + len(email))],
                    add=[Match(manual_start, manual_start + len(manual), "ORG")],
                )
                self.assertEqual(store.saved, {})
                with patch("veilkit.review.detect", side_effect=AssertionError("re-detection")):
                    masked = apply_text_review(text, approval, store, policy_version=POLICY_VERSION)
                detector.assert_called_once_with(text)
                self.assertEqual(len(store.saved), 1)
                self.assertEqual(
                    unveil(masked.text, masked.keyset_id, store, token_mode=token_mode), text
                )
                self.assertEqual(
                    [
                        (s.source_start, s.source_end, s.kind, s.decision)
                        for s in masked.spans
                    ],
                    [
                        (first, manual_start, "EMAIL", "veil"),
                        (manual_start, manual_start + len(manual), "ORG", "veil"),
                        (second, second + len(email), "EMAIL", "keep"),
                        (third, third + len(email), "EMAIL", "veil"),
                    ],
                )
                self.assertEqual(masked.spans[1].sources, ("manual",))
                original_end = output_end = 0
                for span in masked.spans:
                    original = text[span.source_start : span.source_end]
                    replacement = masked.text[span.output_start : span.output_end]
                    self.assertEqual(utf16_range(text, span.source_start, span.source_end), original)
                    self.assertEqual(
                        utf16_range(masked.text, span.output_start, span.output_end), replacement
                    )
                    self.assertEqual(
                        masked.text[output_end : span.output_start],
                        text[original_end : span.source_start],
                    )
                    if span.decision == "keep":
                        self.assertIsNone(span.ordinal)
                        self.assertEqual(replacement, original)
                    elif token_mode == "length":
                        self.assertIsNone(span.ordinal)
                        expected_mask = "".join(
                            ch if ch in ("\r", "\n") else "X" for ch in original
                        )
                        self.assertEqual(replacement, expected_mask)
                        self.assertEqual(span.output_start, span.source_start)
                    else:
                        self.assertEqual(store.saved[masked.keyset_id][span.ordinal], original)
                        self.assertEqual(unveil(replacement, masked.keyset_id, store), original)
                    original_end, output_end = span.source_end, span.output_end
                self.assertEqual(masked.text[output_end:], text[original_end:])
                if token_mode == "key":
                    self.assertEqual([s.ordinal for s in masked.spans], [1, 2, None, 1])
                for record in (plan, approval, masked):
                    self.assertNotIn(email, repr(record))

    def test_manual_ranges_can_adjust_kept_candidate_boundaries(self):
        email = "demo@example.org"
        text = f"Contact {email} today, {email} later"
        first = text.index(email)
        second = text.index(email, first + 1)
        plan = analyze_text(text, policy_version=POLICY_VERSION)
        self.assertEqual(
            [(c.start, c.end, c.kind) for c in plan.candidates],
            [(first, first + len(email), "EMAIL"), (second, second + len(email), "EMAIL")],
        )
        cases = (
            ("widen", Match(0, first + len(email), "CONTACT")),
            ("relabel", Match(first, first + len(email), "LOGIN")),
            ("shift", Match(first + 5, first + len(email) + 6, "HOST")),
        )
        for label, manual in cases:
            with self.subTest(label=label):
                store = TestStore()
                approval = approve_text_review(
                    text,
                    plan,
                    policy_version=POLICY_VERSION,
                    keep=[(first, first + len(email))],
                    add=[manual],
                )
                result = apply_text_review(
                    text, approval, store, policy_version=POLICY_VERSION
                )
                self.assertEqual(unveil(result.text, result.keyset_id, store), text)
                self.assertEqual(
                    list(store.saved[result.keyset_id].values()),
                    list(dict.fromkeys([text[manual.start : manual.end], email])),
                )
                self.assertEqual(
                    [span.source_start for span in result.spans],
                    sorted(span.source_start for span in result.spans),
                )
                (kept,) = [span for span in result.spans if span.decision == "keep"]
                (added,) = [span for span in result.spans if span.sources == ("manual",)]
                other = result.spans[-1]
                self.assertEqual((added.decision, other.decision), ("veil", "veil"))
                self.assertEqual(other.source_start, second)
                self.assertEqual((added.kind, added.sources), (manual.kind, ("manual",)))
                token = result.text[added.output_start : added.output_end]
                self.assertTrue(token.startswith("[[veilkit:"))
                self.assertEqual(
                    result.text[: added.output_start], text[: manual.start]
                )
                self.assertEqual(
                    kept.output_start,
                    added.output_start if manual.start <= first else first,
                )
                self.assertEqual(kept.output_end, added.output_end)
                self.assertTrue(
                    result.text[other.output_start : other.output_end].startswith(
                        "[[veilkit:"
                    )
                )
                self.assertEqual(result.text[other.output_end :], " later")

        with self.assertRaisesRegex(ValueError, "overlap"):
            approve_text_review(
                text,
                plan,
                policy_version=POLICY_VERSION,
                add=[Match(0, first + len(email), "CONTACT")],
            )
        with self.assertRaisesRegex(ValueError, "overlap"):
            approve_text_review(
                text,
                plan,
                policy_version=POLICY_VERSION,
                keep=[(first, first + len(email))],
                add=[Match(0, second + 1, "CONTACT")],
            )

    def test_custom_overlaps_merge_but_adjacent_candidates_remain_independent(self):
        text = "x demo@example.org 0123"
        email_start, email_end = 2, 18
        detector = Mock(return_value=[
            Match(email_end + 1, len(text), "PRIVATE"),
            Match(0, email_start + 1, "NAME"),
            Match(email_end, email_end + 1, "SEP"),
        ])
        plan = analyze_text(text, policy_version=POLICY_VERSION, detector=detector)
        self.assertEqual(
            [(s.start, s.end, s.kind, s.sources) for s in plan.candidates],
            [
                (0, email_end, "EMAIL", ("builtin", "custom")),
                (email_end, email_end + 1, "SEP", ("custom",)),
                (email_end + 1, len(text), "PRIVATE", ("custom",)),
            ],
        )
        expected = detect(text, detector=detector)
        self.assertEqual(
            [Match(s.start, s.end, s.kind) for s in plan.candidates], expected
        )
        skipped = Mock(side_effect=AssertionError("unselected detector"))
        plan = analyze_text(text, policy_version=POLICY_VERSION, policy=Policy(kinds=()), detector=skipped)
        self.assertEqual(plan.candidates, ())

    def test_re_review_keeps_other_keysets_and_rejects_token_edits(self):
        store = TestStore()
        original = "👩‍💻 demo@example.org"
        first = veil(original, store)
        luhn_token = "[[veilkit:4111111111111111abcdefabcdefabcd:1]]"
        text = f"{first.text} / 카드 {luhn_token}\r\n나래"
        end = len(text)
        for policy in (None, Policy()):
            with self.subTest(policy=policy):
                detector = Mock(return_value=[Match(text.index(luhn_token) + 10, text.index(luhn_token) + 24, "CARD")])
                plan = analyze_text(text, policy_version=POLICY_VERSION, policy=policy, numbers=True, detector=detector)
                detector.assert_called_once_with(text)
                self.assertEqual(plan.candidates, ())
                plan = analyze_text(text, policy_version=POLICY_VERSION, policy=policy)
                self.assertEqual(plan.candidates, ())
                crossing = Mock(return_value=[Match(text.index(luhn_token) - 1, end, "NAME")])
                with self.assertRaisesRegex(ValueError, "crosses an existing"):
                    analyze_text(text, policy_version=POLICY_VERSION, policy=policy, detector=crossing)
                with self.assertRaisesRegex(ValueError, "overlaps an existing"):
                    approve_text_review(
                        text, plan, policy_version=POLICY_VERSION,
                        add=[Match(text.index(luhn_token) - 1, end, "NAME")],
                    )
                approval = approve_text_review(
                    text, plan, policy_version=POLICY_VERSION, add=[Match(end - 2, end, "NAME")]
                )
                masked = apply_text_review(text, approval, store, policy_version=POLICY_VERSION)
                self.assertTrue(masked.text.startswith(text[:-2]))
                interim = unveil(masked.text, masked.keyset_id, store)
                self.assertEqual(interim, text)
                self.assertEqual(unveil(interim, first.keyset_id, store), text.replace(first.text, original))

    def test_token_adjacent_email_survives_literal_dictionary_matching(self):
        token = "[[veilkit:4111111111111111abcdefabcdefabcd:1]]"
        email = "seed@example.org"
        text = token + email

        def dictionary_matches(unit):
            for term in ("\x00" + email, email):
                if term in unit:
                    start = unit.index(term)
                    yield Match(start, start + len(term), "DICTIONARY")

        dictionary = Mock()
        dictionary._matches.side_effect = dictionary_matches
        plan = analyze_text(text, policy_version=POLICY_VERSION, dictionary=dictionary)
        self.assertEqual(
            [(span.start, span.end, span.kind) for span in plan.candidates],
            [(len(token), len(text), "EMAIL")],
        )
        approval = approve_text_review(text, plan, policy_version=POLICY_VERSION)
        store = TestStore()
        masked = apply_text_review(text, approval, store, policy_version=POLICY_VERSION)
        self.assertTrue(masked.text.startswith(token))
        self.assertNotIn(email, masked.text)
        self.assertEqual(unveil(masked.text, masked.keyset_id, store), text)

    def test_approval_binds_base_string_contents_and_processing(self):
        class EncodedInput(str):
            def encode(self, encoding="utf-8", errors="strict"):
                return str.encode(self.lower(), encoding, errors)

            def __getitem__(self, key):
                return str.__getitem__(self, key).lower()

        source = EncodedInput("ABC")
        changed = EncodedInput("abc")
        plan = analyze_text(source, mode="all", policy_version=POLICY_VERSION)
        approval = approve_text_review(source, plan, policy_version=POLICY_VERSION)
        store = TestStore()
        with self.assertRaisesRegex(ValueError, "input has changed"):
            apply_text_review(changed, approval, store, policy_version=POLICY_VERSION)
        self.assertEqual(store.saved, {})
        result = apply_text_review(source, approval, store, policy_version=POLICY_VERSION)
        self.assertEqual(unveil(result.text, result.keyset_id, store), "ABC")

    def test_kind_values_and_private_representations(self):
        class Kind(str, Enum):
            ORGANIZATION = "ORG"

        source = "Synthetic Private Phrase"
        version = f"policy-{source}"
        kind_span = Match(0, len(source), Kind.ORGANIZATION)
        custom = analyze_text(source, policy_version=version, detector=lambda _: [kind_span])
        self.assertEqual(custom.candidates[0].kind, "ORG")
        changed_candidate = replace(custom.candidates[0], kind="NAME")
        with self.assertRaisesRegex(ValueError, "plan has changed"):
            approve_text_review(
                source, replace(custom, candidates=(changed_candidate,)), policy_version=version
            )
        plan = analyze_text(source, policy_version=version)
        manual = approve_text_review(source, plan, policy_version=version, add=[kind_span])
        self.assertEqual(manual.added[0].kind, "ORG")
        approval = approve_text_review(
            source, plan, policy_version=version, add=[Match(0, len(source), source)]
        )
        changed = replace(approval, added=(replace(approval.added[0], kind="NAME"),))
        store = TestStore()
        with self.assertRaisesRegex(ValueError, "approval has changed"):
            apply_text_review(source, changed, store, policy_version=version)
        self.assertEqual(store.saved, {})
        result = apply_text_review(source, approval, store, policy_version=version)
        custom_private = analyze_text(
            source, policy_version=version, detector=lambda _: [Match(0, len(source), source)]
        )
        self.assertEqual(result.spans[0].kind, source)
        self.assertNotIn(source, repr(custom_private))
        self.assertNotIn(source, repr(approval))
        self.assertNotIn(source, repr(result))

    def test_invalid_plans_and_decisions_write_nothing(self):
        store = TestStore()
        text = "🙂 demo@example.org 나래"
        plan = analyze_text(text, policy_version=POLICY_VERSION)
        candidate = (plan.candidates[0].start, plan.candidates[0].end)
        approval = approve_text_review(text, plan, policy_version=POLICY_VERSION, keep=[candidate])
        bad_decisions = [
            {"keep": [candidate, candidate]},
            {"keep": [(False, 1)]},
            {"keep": [(candidate[0], candidate[1] - 1)]},
            {"add": [Match(*candidate, "EMAIL")]},
            {"add": [Match(0, 1, "")]},
            {"add": [Match(0, 1, "NAME"), Match(0, 2, "NAME")]},
            {"add": [Match(-1, 1, "NAME")]},
            {"add": [Match(0, len(text) + 1, "NAME")]},
        ]
        for options in bad_decisions:
            with self.subTest(options=options), self.assertRaises(ValueError):
                approve_text_review(text, plan, policy_version=POLICY_VERSION, **options)
        cases = [
            (text, plan, POLICY_VERSION, TypeError, "Expected an Approved"),
            (text, approval, "changed", ValueError, "policy version has changed"),
            (text.replace("나래", "가람"), approval, POLICY_VERSION, ValueError, "input has changed"),
            (text, replace(approval, kept=frozenset()), POLICY_VERSION, ValueError, "approval has changed"),
            (text, replace(approval, plan=replace(plan, token_mode="length")), POLICY_VERSION, ValueError, "plan has changed"),
            (text, replace(approval, plan=replace(plan, format_version=2)), POLICY_VERSION, ValueError, "Unsupported"),
        ]
        for source, candidate_approval, version, error, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(error, message):
                apply_text_review(source, candidate_approval, store, policy_version=version)
        result = apply_text_review(text, approval, store, policy_version=POLICY_VERSION)
        self.assertEqual(result.text, text)
        self.assertIsNone(result.keyset_id)
        self.assertEqual(store.saved, {})

    def test_whole_review_matches_existing_whole_input_contract(self):
        store = TestStore()
        text = "[[veilkit:4111111111111111abcdefabcdefabcd:1]]\r\n🙂"
        detector = Mock(side_effect=AssertionError("whole mode calls no detector"))
        plan = analyze_text(text, policy_version=POLICY_VERSION, mode="all", detector=detector)
        self.assertEqual([(s.kind, s.sources) for s in plan.candidates], [("ALL", ("whole",))])
        approval = approve_text_review(text, plan, policy_version=POLICY_VERSION)
        masked = apply_text_review(text, approval, store, policy_version=POLICY_VERSION)
        self.assertEqual(unveil(masked.text, masked.keyset_id, store), text)
        [span] = masked.spans
        self.assertEqual((span.source_start, span.source_end), (0, len(text)))
        self.assertEqual((span.output_start, span.output_end), (0, len(masked.text)))
