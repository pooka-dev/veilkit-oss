import unittest
import unicodedata
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from veilkit import PiiMatch

from ..generalization.candidates import Candidate
from ..generalization.holdout.build import agree_particle
from .compare import assess
from .review import review_plan
from .round3_fixtures import e0_template, in_015_tune, pb_pairs
from .round3_stats import intervals


class DraftModel:
    def __init__(self, spans, seeds):
        self.spans = spans
        self.seeds = seeds

    def __call__(self, text):
        return iter(self.spans)

    def scored(self, text, *, seeds=None):
        if seeds is not None:
            seeds.extend(self.seeds)
        return iter(self.spans.items())


def span(text, value, kind="NAME"):
    start = text.index(value)
    return PiiMatch(start, start + len(value), kind)


def run(text, scores, option=None, profile="B-public", *, seeds=()):
    with patch(f"{Candidate.__module__}.Model", return_value=DraftModel(scores, seeds)):
        candidate = Candidate(profile, Path("unused"), fp_reduction=option)
    plan = review_plan(candidate, text, policy_version="test/ranked")
    return [PiiMatch(m.start, m.end, m.kind) for m in plan.candidates]


class RankedProseTests(unittest.TestCase):
    def test_round3_recovers_compound_without_swallowing_case_marker(self):
        source = "작성자 독고여혜. 이름은 남궁은 참석했다."
        short = span(source, "독고")
        other = span(source, "남궁")
        self.assertEqual(
            run(source, {short: 2, other: 5}, "r3-full"),
            [span(source, "독고여혜"), other],
        )

    def test_round3_compound_expansion_excludes_particle_after_one_syllable(self):
        for surname, given, suffix in (
            ("남궁", "별", "이"),
            ("남궁", "별", "은"),
            ("독고", " 현", "은"),
            ("황보", "서", "가"),
            tuple(unicodedata.normalize("NFD", part) for part in ("독고", " 현", "은")),
        ):
            with self.subTest(surname=surname, given=given, suffix=suffix):
                source = f"작성자 {surname}{given}{suffix} 서명했다."
                model = span(source, surname)
                actual = run(source, {model: 3}, "r3-full")
                self.assertEqual(actual, [span(source, surname + given)])

    def test_round3_compound_expansion_preserves_unambiguous_two_syllable_name(self):
        for tail in (".", "가 서명했다.", " 님이 서명했다."):
            with self.subTest(tail=tail):
                source = "작성자 남궁별이" + tail
                actual = run(source, {span(source, "남궁"): 3}, "r3-full")
                self.assertEqual(actual, [span(source, "남궁별이")])

    def test_round3_secondary_label_needs_margin_context_and_particle(self):
        source = "교육관에서 피다온이 확인했다. 회의실에서 강나루가 발표했다."
        name = span(source, "피다온")
        other = span(source, "강나루")
        self.assertEqual(
            run(source, {}, "r3-full", seeds=[(name.start, 0.3), (other.start, 1.3)]),
            [name],
        )
        invalid = "교육관에서 피다온가 확인했다."
        self.assertEqual(
            run(invalid, {}, "r3-full", seeds=[(invalid.index("피다온"), 0.3)]), []
        )

    def test_round3_public_cue_does_not_hide_same_surface_as_person(self):
        rows = list(pb_pairs())
        for public, person in zip(rows[::2], rows[1::2], strict=True):
            _, start, end = public["public"][0]
            _, private_start, private_end = person["spans"][0]
            self.assertEqual(
                public["text"][start:end], person["text"][private_start:private_end]
            )
            expected = PiiMatch(private_start, private_end, "NAME")
            self.assertEqual(
                run(public["text"], {PiiMatch(start, end, "NAME"): 20}, "r3-full"), []
            )
            self.assertEqual(run(person["text"], {expected: 20}, "r3-full"), [expected])

    def test_particle_correction_respects_nfd_and_rieul(self):
        self.assertEqual(agree_particle("선우 미혜", "으로 적혔다."), "로 적혔다.")
        self.assertEqual(agree_particle("독고여혜", "을 남겼다."), "를 남겼다.")
        self.assertEqual(agree_particle("옹달", "으로 이동했다."), "로 이동했다.")
        self.assertEqual(
            agree_particle(unicodedata.normalize("NFD", "갈늘산"), "가 확인했다."),
            "이 확인했다.",
        )

    def test_cluster_pairs_resample_recall_difference_and_document_tails(self):
        rows = [
            dict(id=i, family=str(i), text="한설", spans=[("PERSON", 0, 2)], public=[])
            for i in range(2)
        ]
        baseline = [
            assess(row, SimpleNamespace(candidates=[PiiMatch(0, 2, "NAME")]))
            for row in rows
        ]
        candidate = [baseline[0], assess(rows[1], SimpleNamespace(candidates=[]))]
        result = intervals(rows, baseline, candidate)
        self.assertEqual(result["clusters"], 2)
        self.assertEqual(result["metrics"]["PERSON/recall_delta"]["estimate"], -0.5)
        self.assertEqual(result["metrics"]["PERSON/recall_delta"]["ci95"], [-1, 0])
        self.assertEqual(result["metrics"]["document_fp/p90"]["ci95"], [0, 0])

    def test_family_normalization_and_reviewed_015_partition(self):
        self.assertEqual(
            e0_template({"family": "holdout-ko-KR-prose-2-lines-corrupted"}),
            "prose-2-lines",
        )
        self.assertEqual(e0_template({"family": "tuning-ko-KR-form-table"}), "form")
        self.assertTrue(
            in_015_tune({"family": "incident-ledger", "cluster": "incident-ledger-1"})
        )
        self.assertTrue(
            in_015_tune({"family": "incident-ledger", "cluster": "incident-ledger-2"})
        )
        self.assertTrue(
            in_015_tune({"family": "custody-log", "cluster": "custody-log-2"})
        )
        self.assertFalse(
            in_015_tune({"family": "field-dispatch", "cluster": "field-dispatch-2"})
        )

    def test_ranked_path_still_rejects_a_model_span_crossing_a_token(self):
        text = "김온[[veilkit:feed0220feed0220feed0220feed0220:1]] 뒤"
        crossing = PiiMatch(0, text.index("뒤"), "NAME")
        with self.assertRaisesRegex(ValueError, "crosses an existing Veilkit token"):
            run(text, {crossing: 4}, "r3-full")

    def test_context_reduces_low_margin_title_and_retains_strong_candidate(self):
        text = "조리사님이 방문했다. 공개 기관명: 통계청."
        title = span(text, "조리사")
        body = span(text, "통계청", "ORG")
        self.assertEqual(run(text, {title: 0.1, body: 8}, "weighted"), [])
        self.assertEqual(run(text, {title: 20, body: 8}, "weighted"), [title])
        self.assertEqual(run(text, {title: 0.1, body: 20}, "weighted"), [body])
        self.assertEqual(run(text, {title: 0.1, body: 8}), [title, body])

    def test_explicit_decomposed_name_maps_to_original_offsets(self):
        name = unicodedata.normalize("NFD", "피다온")
        text = f"📝 기록한 사람은 {name}이다. [이름] = 김다온"
        self.assertEqual(
            run(text, {}, "weighted"), [span(text, name), span(text, "김다온")]
        )

    def test_public_list_stops_at_sentence_boundary(self):
        text = "공개 예시: 작성자 김도란. 작성자 이보라."
        first = span(text, "김도란")
        second = span(text, "이보라")
        self.assertEqual(run(text, {first: 10, second: 10}, "weighted"), [second])

    def test_org_repair_requires_evidence_and_does_not_change_explicit_name(self):
        text = "[이름] = 김다온\n[기관명] = 김다온가로연구소"
        org = span(text, "김다온가로연구소", "ORG")
        organization_fragment = span(text, "가로연구소", "ORG")
        self.assertEqual(
            run(text, {organization_fragment: 1}, "weighted"),
            [span(text, "김다온"), org],
        )
        self.assertEqual(run(text, {}, "weighted"), [span(text, "김다온")])

    def test_cap_removes_low_margin_extra_and_keeps_builtin_email(self):
        names = ("조수하", "방유란", "편나림", "최지오", "윤하민", "오설아")
        text = " / ".join((*names, "review@example.test"))
        scores = {span(text, name): index for index, name in enumerate(names)}
        email = span(text, "review@example.test", "EMAIL")
        actual = run(text, scores, "bounded")
        self.assertEqual(actual, [span(text, name) for name in names[1:]] + [email])

    def test_exact_agreement_uses_b_and_c_without_requiring_both_models(self):
        text = "작성자 김다온. 소속 기관은 물결센터."
        org = span(text, "물결센터", "ORG")
        self.assertIn(span(text, "김다온"), run(text, {org: 1}, profile="C-plus"))
        for profile in ("B-public", "C-plus"):
            self.assertEqual(run(text, {org: 1}, "agreement", profile), [org])


if __name__ == "__main__":
    unittest.main()
