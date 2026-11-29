import json
import re
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from .span_projection import ProjectionError, build_analysis_view, project_spans

_CORPUS = Path(__file__).with_name("corpus.jsonl")
_EXPANDED_CORPUS = _CORPUS.with_name("corpus.v2.jsonl")
_FROZEN_HASHES = {
    _CORPUS: "a35163631a8f7e76e5293bd5b22d37e55d3ff4a5322b6c3757cc882a37763010",
    _EXPANDED_CORPUS: "a1a65ef6e8808574a008e0a527af65f2a3fe9180d03d625642e4761a9cfdb135",
}
_BREAK = re.compile(r"\r\n|\n")


def _rows(path=_CORPUS):
    with path.open(encoding="utf-8") as corpus:
        return [json.loads(line) for line in corpus]


def _analysis_candidate(row, marked):
    _, start, _, value = marked
    folds = [start + match.start() for match in _BREAK.finditer(value)]
    view = build_analysis_view(row["text"], fold_at=folds, blocked_spans=row["tokens"])
    analysis_start = view.source_boundaries.index(start)
    analysis_end = analysis_start + len(_BREAK.sub(" ", value))
    return view, analysis_start, analysis_end


class ProjectionTests(TestCase):
    def test_fold_tracks_both_source_edges(self):
        for original, right in (("가\n나", 2), ("가\r\n나", 3)):
            with self.subTest(original=original):
                view = build_analysis_view(original, fold_at=[1])
                self.assertEqual(view.text, "가 나")
                self.assertEqual(view.source_boundaries, (0, 1, right, right + 1))
                self.assertEqual(view.project(0, 3), (0, right + 1))
                self.assertEqual(view.project(0, 1), (0, 1))
                self.assertEqual(view.project(2, 3), (right, right + 1))
                self.assertEqual(original[slice(*view.project(0, 3))], original)

    def test_mixed_folds_keep_all_other_characters(self):
        original = "🫧가\r\n 나\n\t다"
        view = build_analysis_view(original, fold_at=[2, 6])
        self.assertEqual(view.text, "🫧가  나 \t다")
        self.assertEqual(view.source_boundaries, (0, 1, 2, 4, 5, 6, 7, 8, 9))
        self.assertEqual(view.project(1, 5), (1, 6))
        self.assertEqual(view.project(4, 8), (5, 9))
        accepted, rejected, separators = project_spans(view, [(1, 8)])
        self.assertEqual(accepted, [])
        self.assertEqual(rejected, {"multi_break": 1})
        self.assertEqual(separators, {})

    def test_blank_lines_override_requested_folds(self):
        for separator in ("\n", "\r\n"):
            for blank in ("", " \t", "\xa0\u3000"):
                with self.subTest(separator=separator, blank=blank):
                    original = separator.join(("가", blank, "나"))
                    view = build_analysis_view(
                        original, fold_at=[match.start() for match in _BREAK.finditer(original)]
                    )
                    self.assertEqual(view.text, original)
                    accepted, rejected, separators = project_spans(view, [(0, len(original))])
                    self.assertEqual(accepted, [])
                    self.assertEqual(rejected, {"blocked_boundary": 1})
                    self.assertEqual(separators, {separator: 2})

    def test_whitespace_and_split_combining_marks_reject_endpoints(self):
        view = build_analysis_view("가 \n  나", fold_at=[2])
        for left, right in ((0, 2), (3, 6), (1, 6)):
            with self.subTest(span=(left, right)):
                with self.assertRaisesRegex(ProjectionError, "^ambiguous_endpoint$"):
                    view.project(left, right)

        view = build_analysis_view("가\n\u0301나 e\u0301", fold_at=[1])
        for left, right in ((0, 3), (2, 4), (5, 6)):
            with self.subTest(span=(left, right)):
                with self.assertRaisesRegex(ProjectionError, "^ambiguous_endpoint$"):
                    view.project(left, right)
        self.assertEqual(view.project(5, 7), (5, 7))

    def test_non_bmp_characters_before_and_inside_source_span(self):
        original = "🫧가\r\n𠮷"
        view = build_analysis_view(original, fold_at=[2])
        self.assertEqual(view.text, "🫧가 𠮷")
        start, end = view.project(1, 4)
        self.assertEqual((start, end), (1, 5))
        utf16 = original.encode("utf-16-le")
        self.assertEqual(len(original[:start].encode("utf-16-le")) // 2, 2)
        self.assertEqual(len(original[:end].encode("utf-16-le")) // 2, 7)
        self.assertEqual(utf16[2 * 2 : 7 * 2].decode("utf-16-le"), original[start:end])

    def test_counts_each_rejection_reason_separately(self):
        view = build_analysis_view("가\r\n나\n다", fold_at=[1])
        accepted, rejected, separators = project_spans(
            view, [(0, 3), (1, 3), (0, 2), (2, 3), (2, 5), (0, 6), (2, 2), (True, 3)]
        )
        self.assertEqual(accepted, [(0, 4), (3, 4)])
        self.assertEqual(
            rejected,
            {"ambiguous_endpoint": 2, "blocked_boundary": 1, "invalid_bounds": 3},
        )
        self.assertEqual(separators, {"\n": 1})

    def test_cuts_and_protected_ranges_override_approved_fold(self):
        original = "가\r\n나"
        for options in ({"cuts": [1]}, {"cuts": [2]}, {"blocked_spans": [(1, 3)]}):
            with self.subTest(options=options):
                view = build_analysis_view(original, fold_at=[1], **options)
                self.assertEqual(view.text, original)
                with self.assertRaisesRegex(ProjectionError, "^blocked_boundary$"):
                    view.project(0, 4)

        view = build_analysis_view("가나", cuts=[1])
        self.assertEqual(view.project(0, 1), (0, 1))
        self.assertEqual(view.project(1, 2), (1, 2))
        with self.assertRaisesRegex(ProjectionError, "^blocked_boundary$"):
            view.project(0, 2)

    def test_only_complete_lf_and_crlf_are_foldable(self):
        for original, start in (("가\r\n나", 2), ("가\r나", 1), ("가\u2029나", 1)):
            with self.subTest(original=original):
                with self.assertRaisesRegex(ValueError, "complete LF or CRLF"):
                    build_analysis_view(original, fold_at=[start])
                view = build_analysis_view(original)
                with self.assertRaisesRegex(ProjectionError, "^blocked_boundary$"):
                    view.project(0, len(original))

    def test_counts_unsupported_separators_individually(self):
        for separator in "\r\v\f\x1c\x1d\x1e\x85\u2028\u2029":
            with self.subTest(separator=separator):
                view = build_analysis_view(f"가{separator}나")
                accepted, rejected, separators = project_spans(view, [(0, 3)])
                self.assertEqual(accepted, [])
                self.assertEqual(rejected, {"blocked_boundary": 1})
                self.assertEqual(separators, {separator: 1})

    def test_corpus_freeze_hashes(self):
        for path, digest in _FROZEN_HASHES.items():
            with self.subTest(corpus=path.name):
                self.assertEqual(sha256(path.read_bytes()).hexdigest(), digest)

    def test_frozen_slice_labels_and_projections(self):
        rows = _rows()
        self.assertEqual(len({row["id"] for row in rows}), 18)
        expanded = _rows(_EXPANDED_CORPUS)
        self.assertEqual(len({row["id"] for row in expanded}), 24)
        rows.extend(expanded)
        expected_breaks = {"LF": {"\n"}, "CRLF": {"\r\n"}, "none": set()}
        for row in rows:
            with self.subTest(case=row["id"]):
                source = row["text"]
                breaks = _BREAK.findall(source)
                self.assertEqual(set(breaks), expected_breaks[row["line_ending"]])
                for start, end in row["tokens"]:
                    self.assertRegex(
                        source[start:end], r"^\[\[veilkit:[0-9a-f]{32}:1\]\]$"
                    )
                for marked in row["spans"]:
                    _, start, end, value = marked
                    self.assertEqual(source[start:end], value)
                    view, left, right = _analysis_candidate(row, marked)
                    self.assertEqual(view.text[left:right], _BREAK.sub(" ", value))
                    if "multi_break" in row["tags"]:
                        with self.assertRaisesRegex(ProjectionError, "^multi_break$"):
                            view.project(left, right)
                    else:
                        self.assertEqual(view.project(left, right), (start, end))
                for _, start, end, value in row["forbidden_joins"]:
                    self.assertEqual(source[start:end], value)
                    view = build_analysis_view(source, blocked_spans=row["tokens"])
                    with self.assertRaisesRegex(ProjectionError, "^blocked_boundary$"):
                        view.project(start, end)
                    if "token_between" in row["tags"]:
                        fold = start + _BREAK.search(value).start()
                        view = build_analysis_view(
                            source, fold_at=[fold], blocked_spans=row["tokens"]
                        )
                        left = view.source_boundaries.index(start)
                        right = view.source_boundaries.index(end)
                        with self.assertRaisesRegex(
                            ProjectionError, "^blocked_boundary$"
                        ):
                            view.project(left, right)


class ReviewRoundTripTests(TestCase):
    def test_projected_spans_restore_through_011_in_both_modes(self):
        from veilkit import (
            DetectionPolicy,
            PiiMatch,
            SQLiteKeysetStore,
            analyze_text,
            apply_text_review,
            approve_text_review,
        )

        from ..address_start.review_checks import check_applied

        with TemporaryDirectory() as directory:
            store = SQLiteKeysetStore(
                Path(directory) / "synthetic.sqlite3", plaintext=True
            )
            for row in _rows():
                if not row["spans"] or row["line_ending"] == "none":
                    continue
                source = row["text"]
                marked = row["spans"][0]
                kind, start, end, value = marked
                view, left, right = _analysis_candidate(row, marked)
                projected = PiiMatch(*view.project(left, right), kind)
                policy = DetectionPolicy(
                    regions=(), kinds={kind}, sensitive_fields=False
                )

                def detector(text):
                    self.assertEqual(text, source)
                    return [projected]

                for mode in ("key", "length"):
                    with self.subTest(case=row["id"], mode=mode):
                        version = f"022/cp01/{mode}"
                        plan = analyze_text(
                            source,
                            policy_version=version,
                            policy=policy,
                            token_mode=mode,
                            detector=detector,
                        )
                        self.assertEqual(
                            [(m.kind, m.start, m.end, m.sources) for m in plan.candidates],
                            [(kind, start, end, ("custom",))],
                        )
                        approval = approve_text_review(
                            source, plan, policy_version=version
                        )
                        result = apply_text_review(
                            source, approval, store, policy_version=version
                        )
                        self.assertEqual(len(result.spans), 1)
                        span = result.spans[0]
                        self.assertEqual(
                            (span.source_start, span.source_end), (start, end)
                        )
                        self.assertEqual(
                            source[span.source_start : span.source_end], value
                        )
                        self.assertIn("\n", value)
                        self.assertEqual(span.decision, "veil")
                        self.assertIsNotNone(result.keyset_id)
                        check_applied(source, result, mode, store)

    def test_projected_org_merges_with_same_kind_builtin_in_011(self):
        from veilkit import (
            DetectionPolicy,
            PiiMatch,
            SQLiteKeysetStore,
            analyze_text,
            apply_text_review,
            approve_text_review,
        )

        from ..address_start.review_checks import check_applied

        policy = DetectionPolicy(kinds={"ORG", "EMAIL"}, korean_prose=True)
        for separator in ("\n", "\r\n"):
            value = f"별심지기록{separator}비눗결보존연구소"
            source = f"🪁 비공개 수신처 «{value}» / 022@example.test"
            start = source.index(value)
            end = start + len(value)
            row = {"text": source, "tokens": []}
            view, left, right = _analysis_candidate(row, ("ORG", start, end, value))
            projected = PiiMatch(*view.project(left, right), "ORG")
            with TemporaryDirectory() as directory:
                store = SQLiteKeysetStore(
                    Path(directory) / "synthetic.sqlite3", plaintext=True
                )
                for mode in ("key", "length"):
                    with self.subTest(separator=separator, mode=mode):
                        options = {
                            "policy_version": "022/cp01/builtin",
                            "policy": policy,
                            "token_mode": mode,
                        }
                        baseline = analyze_text(source, **options)
                        self.assertEqual(
                            [(m.start, m.end, m.kind) for m in baseline.candidates],
                            [(source.index("비눗결"), end, "ORG"),
                             (source.index("022@"), len(source), "EMAIL")],
                        )
                        plan = analyze_text(source, detector=lambda _: [projected], **options)
                        org, email = plan.candidates
                        self.assertEqual((org.start, org.end, org.kind), (start, end, "ORG"))
                        self.assertEqual(org.sources, ("builtin", "custom"))
                        self.assertEqual(email, baseline.candidates[1])
                        version = options["policy_version"]
                        approval = approve_text_review(source, plan, policy_version=version)
                        result = apply_text_review(source, approval, store, policy_version=version)
                        check_applied(source, result, mode, store)
