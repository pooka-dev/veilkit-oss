import unittest
import unicodedata
from pathlib import Path
from unittest.mock import patch

from veilkit import PiiMatch

from ..generalization.candidates import Candidate
from .review import review_plan


class DraftModel:
    def __init__(self, spans):
        self.spans = spans

    def __call__(self, text):
        return iter(self.spans)

    def scored(self, text):
        return iter(self.spans.items())


def span(text, value, kind="NAME"):
    start = text.index(value)
    return PiiMatch(start, start + len(value), kind)


def run(text, scores, option=None, profile="B-public"):
    with patch(f"{Candidate.__module__}.Model", return_value=DraftModel(scores)):
        candidate = Candidate(profile, Path("unused"), fp_reduction=option)
    plan = review_plan(candidate, text, policy_version="test/ranked")
    return [PiiMatch(m.start, m.end, m.kind) for m in plan.candidates]


class RankedProseTests(unittest.TestCase):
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
