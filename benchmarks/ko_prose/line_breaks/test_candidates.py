from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from veilkit import (
    DetectionPolicy,
    PiiMatch,
    SQLiteKeysetStore,
    analyze_text,
    apply_text_review,
    approve_text_review,
    detect,
)

from ..address_start.review_checks import check_applied
from .candidates import comparison_extras, line_break_candidates, review_extras
from .compare import compare, score
from .corpora import CORPORA, load_corpus


class LineBreakCandidateTests(TestCase):
    def test_frozen_cases_generate_exact_or_documented_partial_candidates(self):
        for row in (row for filename in CORPORA for row in load_corpus(filename)):
            with self.subTest(case=row["id"]):
                deferred = {"admin_variant", "org_context_absent"}.intersection(row["tags"])
                expected = [
                    PiiMatch(start, end, kind)
                    for kind, start, end, value in row["spans"]
                    if "\n" in value and not deferred
                ]
                found, _ = line_break_candidates(row["text"])
                if "multi_break" in row["tags"]:
                    separator = "\r\n" if row["line_ending"] == "CRLF" else "\n"
                    partial, _ = row["spans"][0][3].rsplit(separator, 1)
                    start = expected[0].start
                    self.assertEqual(found, [PiiMatch(start, start + len(partial), "ADDRESS")])
                elif {"road", "lot"}.intersection(row["tags"]):
                    value = row["spans"][0][3]
                    start = expected[0].start + value.index(" ") + 1
                    self.assertEqual(found, [PiiMatch(start, expected[0].end, "ADDRESS")])
                else:
                    self.assertEqual(found, expected)

    def test_address_before_period_and_detail_after_wrapped_number(self):
        for right in ("8541.", "8541 305동 1201호.", "2048. 9. 4.", "12-3. 항목 정리"):
            source = f"연분홍물감로\n{right}"
            with self.subTest(right=right):
                actual, _ = line_break_candidates(source)
                expected = [PiiMatch(0, len(source) - 1, "ADDRESS")] if right.startswith("8541") else []
                self.assertEqual(actual, expected)

    def test_number_separated_from_nonaddress_unit_is_still_an_item(self):
        for value in ("2971 건 접수", "12 개 항목", "2048 년 결산", "12-3 번 안건"):
            with self.subTest(value=value):
                self.assertEqual(line_break_candidates(f"하루비눗방울로\n{value}")[0], [])

    def test_separate_organizations_are_not_joined_inside_protected_field(self):
        source = "보호 기관 은실결연구소\n종이조각센터"
        self.assertEqual(line_break_candidates(source)[0], [])

    def test_organization_joins_general_fields_and_blocks_public_headings(self):
        for label in ("수신처:", "기관명：", "소속 = ", "의뢰 기관은 "):
            source = f"{label} 별무게기록\n자료보존연구소"
            with self.subTest(label=label):
                self.assertEqual(
                    line_break_candidates(source)[0],
                    [PiiMatch(source.index("별무게"), len(source), "ORG")],
                )
        for label in ("공개용 수신처:", "【공지】 기관명:", "별첨 수신처:"):
            with self.subTest(label=label):
                source = f"{label} 별무게기록\n자료보존연구소"
                self.assertEqual(line_break_candidates(source)[0], [])

    def test_admin_variant_requires_both_ordered_prefix_and_numbered_body(self):
        for prefix, expected_start in (
            ("새모래군 찰칵나루읍", 0),
            ("찰칵나루읍 새모래군", None),
            ("일반 메모 새모래군 찰칵나루읍", None),
            ("비공개 주소 새모래군 찰칵나루읍", len("비공개 주소 ")),
            ("배달 위치 [새모래군 찰칵나루읍", len("배달 위치 [")),
        ):
            for body, numbered in (("달콩물비늘길 7521-38", True), ("달콩물비늘길", False)):
                source = f"{prefix}\r\n{body}"
                with self.subTest(prefix=prefix, body=body):
                    self.assertEqual(line_break_candidates(source)[0], [])
                    found, _ = line_break_candidates(source, administrative=True)
                    expected = []
                    if expected_start is not None and numbered:
                        expected = [PiiMatch(expected_start, len(source), "ADDRESS")]
                    self.assertEqual(found, expected)

        for row in load_corpus("corpus.v2.jsonl"):
            if "admin_variant" in row["tags"]:
                marked = row["forbidden_joins"] or row["spans"]
                (kind, start, end, _), = marked
                self.assertEqual(line_break_candidates(row["text"])[0], [])
                self.assertEqual(
                    line_break_candidates(row["text"], administrative=True)[0],
                    [PiiMatch(start, end, kind)],
                )

    def test_021_extends_only_guarded_same_line_address_prefix(self):
        for separator in ("\n", "\r\n"):
            for before, prefix, included in (
                ("반송 주소: ", "가람뜰구", True),
                ("대조 주소는 (", "새벽고리면", True),
                ("안쪽 ", "서울특별시 가람뜰구", True),
                ("반송 주소: ", "10시", False),
                ("반송 주소: ", "끝나면", False),
                ("반송 주소: ", "친구", False),
                ("반송 주소: ", "서울시 끝나면", False),
                ("반송 주소: ", "서울시 친구", False),
            ):
                with self.subTest(separator=separator, prefix=prefix):
                    source = f"{before}{prefix}\t낮별솟음로{separator}7421-86"
                    start = source.index("낮별")
                    narrow = PiiMatch(start, len(source), "ADDRESS")
                    self.assertEqual(line_break_candidates(source)[0], [narrow])
                    combined, _ = line_break_candidates(source, use_021=True)
                    self.assertEqual(
                        combined,
                        [PiiMatch(len(before) if included else start, len(source), "ADDRESS")],
                    )
                    if included:
                        projected, counts = line_break_candidates(
                            source, use_021=True, blocked_spans=[(len(before), len(before) + 1)]
                        )
                        self.assertEqual(projected, [narrow])
                        self.assertEqual(
                            counts, {"blocked_boundary": 1, "same_line_prefix_fallback": 1}
                        )

    def test_token_and_supplied_cut_override_shape(self):
        token = "[[veilkit:feed0220feed0220feed0220feed0220:1]]"
        source = f"낮별솟음로\r\n7421-86{token}"
        previous = source.index("\r")
        exact = PiiMatch(0, source.index(token), "ADDRESS")
        self.assertEqual(line_break_candidates(source)[0], [exact])
        found, counts = line_break_candidates(source, cuts=[previous])
        self.assertEqual(found, [])
        self.assertEqual(counts, {"blocked_boundary": 1, ("blocked_separator", "\r\n"): 1})

    def test_outside_same_kind_keeps_nonoverlap(self):
        text = "빛소리로\n7421-86 / 확인"
        extra, counts = review_extras(
            text, [PiiMatch(0, 12, "ADDRESS")], [PiiMatch(5, len(text), "ADDRESS")]
        )
        self.assertEqual(extra, [PiiMatch(0, 4, "ADDRESS")])
        self.assertEqual(counts, {"same_kind_clipped": 1})

    def test_neighboring_proposals_cannot_join_two_breaks_in_011(self):
        text = "몽돌리본길\n7561-83\n502호"
        protected = PiiMatch(6, 13, "ADDRESS")
        proposals = [PiiMatch(0, 13, "ADDRESS"), PiiMatch(6, len(text), "ADDRESS")]
        extra, counts = review_extras(text, proposals, [protected])
        self.assertEqual(extra, [PiiMatch(0, 13, "ADDRESS"), PiiMatch(14, len(text), "ADDRESS")])
        self.assertEqual(counts["proposal_clipped"], 1)


class ReviewCandidateTests(TestCase):
    def test_cross_kind_overlap_clips_before_011_and_restores(self):
        value = "낮별솟음로\r\n7421-86"
        source = f"🫧 {value} fake022@example.test"
        policy = DetectionPolicy(kinds={"ADDRESS", "EMAIL"}, korean_prose=True)
        email = PiiMatch(source.index("fake022"), len(source), "EMAIL")
        address = PiiMatch(source.index(value), source.index(value) + len(value), "ADDRESS")
        proposals = [PiiMatch(address.start, email.start + 2, "ADDRESS")]
        self.assertEqual(detect(source, policy=policy), [email])
        extras, counts = review_extras(source, proposals, [email])
        self.assertEqual(extras, [address])
        self.assertEqual(counts, {"other_kind_clipped": 1})
        with TemporaryDirectory() as directory:
            store = SQLiteKeysetStore(Path(directory) / "synthetic.sqlite3", plaintext=True)
            for mode in ("key", "length"):
                with self.subTest(mode=mode):
                    plan = analyze_text(
                        source, policy_version="022/clip", policy=policy,
                        token_mode=mode, detector=lambda _: extras,
                    )
                    self.assertEqual(
                        [PiiMatch(m.start, m.end, m.kind) for m in plan.candidates],
                        [address, email],
                    )
                    approval = approve_text_review(source, plan, policy_version="022/clip")
                    result = apply_text_review(source, approval, store, policy_version="022/clip")
                    check_applied(source, result, mode, store)

    def test_three_paths_preserve_same_line_candidates_and_apply_exact_wrap(self):
        policy = DetectionPolicy()
        paths = ((False, False), (True, False), (True, True))
        same_line = "새벽고리면 으뜸자개리 6381-47번지"
        for separator in ("\n", "\r\n"):
            address = f"낮별솟음로{separator}7421-86"
            source = f"🫧 기존 주소 [{same_line}].{separator}{separator}반송 주소 [{address}]."
            baseline = detect(source, policy=policy)
            start = source.index(address)
            gold = PiiMatch(start, start + len(address), "ADDRESS")
            with TemporaryDirectory() as directory:
                store = SQLiteKeysetStore(Path(directory) / "synthetic.sqlite3", plaintext=True)
                for mode in ("key", "length"):
                    for use_022, use_021 in paths:
                        with self.subTest(
                            separator=separator, mode=mode, use_022=use_022, use_021=use_021
                        ):
                            extras, _ = comparison_extras(
                                source, baseline, line_breaks=use_022, use_021=use_021
                            )
                            plan = analyze_text(
                                source, policy_version="022/paths", policy=policy,
                                token_mode=mode, detector=lambda _: extras,
                            )
                            actual = [PiiMatch(m.start, m.end, m.kind) for m in plan.candidates]
                            self.assertEqual(gold in actual, use_022)
                            prior, _ = comparison_extras(source, baseline, use_021=use_021)
                            same_line_matches = [
                                m for m in actual if m.end <= source.index(separator)
                            ]
                            self.assertEqual(same_line_matches, prior)
                            approval = approve_text_review(source, plan, policy_version="022/paths")
                            result = apply_text_review(source, approval, store, policy_version="022/paths")
                            check_applied(source, result, mode, store)


class ScoreTests(TestCase):
    def test_partial_fragments_and_forbidden_join_are_separate_counts(self):
        row = {
            "text": "가\r\n나\n다",
            "line_ending": "CRLF",
            "tags": ["paragraph"],
            "spans": [["ADDRESS", 0, 4, "가\r\n나"]],
            "forbidden_joins": [["ADDRESS", 3, 6, "나\n다"]],
        }
        predictions = [
            PiiMatch(0, 1, "ADDRESS"),
            PiiMatch(3, 4, "ADDRESS"),
            PiiMatch(3, 6, "ORG"),
        ]
        self.assertEqual(
            score(row, predictions),
            {
                ("CRLF", "ADDRESS", "gold"): 1,
                ("CRLF", "ADDRESS", "exact_fn"): 1,
                ("CRLF", "ADDRESS", "partial"): 1,
                ("CRLF", "ADDRESS", "split"): 1,
                ("same_line", "ADDRESS", "exact_fp"): 2,
                ("LF", "ORG", "exact_fp"): 1,
                ("CRLF", "ADDRESS", "all", "forbidden_gold"): 1,
                ("CRLF", "ADDRESS", "all", "forbidden_hit"): 1,
                ("CRLF", "ADDRESS", "paragraph", "forbidden_gold"): 1,
                ("CRLF", "ADDRESS", "paragraph", "forbidden_hit"): 1,
            },
        )

    def test_separate_exact_and_partial_output_for_three_paths(self):
        rows = [
            next(row for row in load_corpus("corpus.jsonl") if row["id"] == "lf-lot"),
            next(
                row for row in load_corpus("corpus.v2.jsonl")
                if row["id"] == "v2-crlf-address-detail-unit"
            ),
        ]
        result = compare(rows)
        self.assertEqual(result["same_line"]["scores"]["CRLF/ADDRESS/exact_fn"], 1)
        for path in ("022", "022_with_021"):
            with self.subTest(path=path):
                self.assertEqual(result[path]["scores"]["CRLF/ADDRESS/exact_tp"], 1)
                self.assertEqual(
                    result[path]["exact_rates"]["CRLF/ADDRESS"], {"precision": 1, "recall": 1}
                )
        self.assertEqual(result["022"]["scores"]["LF/ADDRESS/partial"], 1)
        self.assertEqual(result["022_with_021"]["scores"]["LF/ADDRESS/exact_tp"], 1)
