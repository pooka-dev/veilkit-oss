import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from veilkit import PiiMatch, SQLiteKeysetStore, apply_text_review, approve_text_review

from ..address_start.review_checks import check_applied
from ..generalization.candidates import Candidate
from .compare import fp_distribution, partition
from .review import review_plan


def match(text, value, kind="NAME"):
    start = text.index(value)
    return PiiMatch(start, start + len(value), kind)


def plan_spans(plan):
    return [PiiMatch(m.start, m.end, m.kind) for m in plan.candidates]


class PersonFalsePositiveTests(unittest.TestCase):
    def candidate(self, profile, predictions, option=None):
        with patch(f"{Candidate.__module__}.Model", return_value=lambda _: predictions):
            if option is None:
                return Candidate(profile, Path("unused"))
            return Candidate(profile, Path("unused"), fp_reduction=option)

    def test_public_context_preserves_private_org_and_address(self):
        text = "공개 기관명: 물결조사센터. 수임기관: 조각별센터. 주소: 서울시 종로구 달빛길 25."
        public = match(text, "물결조사센터", "ORG")
        private = match(text, "조각별센터", "ORG")
        address = match(text, "서울시 종로구 달빛길 25", "ADDRESS")
        for profile in ("B-public", "C-plus"):
            with self.subTest(profile=profile):
                baseline = self.candidate(profile, [public, private, address])
                filtered = self.candidate(
                    profile, [public, private, address], "public-context"
                )
                unchanged = plan_spans(
                    review_plan(baseline, text, policy_version="test/base")
                )
                self.assertIn(public, unchanged)
                actual = plan_spans(
                    review_plan(filtered, text, policy_version="test/public")
                )
                self.assertNotIn(public, actual)
                self.assertIn(private, actual)
                self.assertEqual(actual, [span for span in unchanged if span != public])
                self.assertTrue(
                    any(
                        span.kind == "ADDRESS" and span.start == address.start
                        for span in actual
                    )
                )

    def test_title_fragment_and_contextual_name_repair(self):
        text = "조리사님께 전달했다. 기록에 서명한 피다온이었다. 명수 씨는 기다렸다."
        title = match(text, "조리사")
        wrong_type = match(text, "피", "ORG")
        late_start = match(text, "다온")
        name = match(text, "명수")
        fixed = match(text, "피다온")
        candidate = self.candidate(
            "B-public", [title, wrong_type, late_start, name], "person-context"
        )
        actual = plan_spans(review_plan(candidate, text, policy_version="test/person"))
        self.assertEqual(actual, [fixed, name])

    def test_context_free_name_and_line_boundary(self):
        text = "공개 기관명:\n물결조사센터. 조리사 씨, 박온은 참석했다. 김은 서명했다."
        organization = match(text, "물결조사센터", "ORG")
        name = match(text, "조리사")
        short_name = match(text, "박온")
        surname = match(text, "김")
        candidate = self.candidate(
            "B-public", [organization, name, short_name, surname], "combined"
        )
        self.assertEqual(
            plan_spans(review_plan(candidate, text, policy_version="test/line")),
            [organization, name, short_name, surname],
        )

    @unittest.skipUnless(find_spec("cryptography"), "requires veilkit[encryption]")
    def test_round_trip_and_builtin_source_in_both_token_modes(self):
        token = "[[veilkit:feed0220feed0220feed0220feed0220:1]]"
        text = f"🧭 기록에 서명한 피다온이다. {token} e\u0301 user@example.test"
        prediction = match(text, "다온")
        email = match(text, "user@example.test", "EMAIL")
        candidate = self.candidate("B-public", [prediction], "combined")
        with TemporaryDirectory() as directory:
            store = SQLiteKeysetStore(
                Path(directory) / "keysets.sqlite3", key=b"k" * 32
            )
            for mode in ("key", "length"):
                revision = f"test/{mode}"
                plan = review_plan(
                    candidate, text, policy_version=revision, token_mode=mode
                )
                self.assertEqual(plan_spans(plan), [match(text, "피다온"), email])
                self.assertEqual(
                    [m.sources for m in plan.candidates], [("custom",), ("builtin",)]
                )
                approved = approve_text_review(text, plan, policy_version=revision)
                result = apply_text_review(
                    text, approved, store, policy_version=revision
                )
                self.assertIn(token, result.text)
                check_applied(text, result, mode, store)

    def test_invalid_option_and_unsupported_profile_fail(self):
        with self.assertRaises(ValueError):
            self.candidate("B-public", [], "typo")
        with self.assertRaises(ValueError):
            self.candidate("A", [], "combined")

    def test_partition_and_document_quantiles(self):
        self.assertEqual(partition("CP04", {"family": "minutes"}), "tune")
        self.assertEqual(partition("CP04", {"family": "contract"}), "check")
        self.assertEqual(
            partition(
                "015", {"family": "exhibit-intake", "cluster": "exhibit-intake-2"}
            ),
            "tune",
        )
        self.assertEqual(
            partition(
                "015", {"family": "field-dispatch", "cluster": "field-dispatch-2"}
            ),
            "check",
        )
        values = fp_distribution([0, 0, 1, 5, 12, 5, 2, 0, 1, 1])
        self.assertEqual(
            (values["median"], values["p90"], values["maximum"]), (1, 5, 12)
        )
        self.assertEqual(values["histogram"][0], 3)


if __name__ == "__main__":
    unittest.main()
