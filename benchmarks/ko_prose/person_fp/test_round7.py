"""Regressions for the public filter's context, source and coordinate boundaries."""

import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from veilkit import (
    DetectionPolicy,
    PiiMatch,
    SQLiteKeysetStore,
    apply_text_review,
    approve_text_review,
)

from ..address_start.review_checks import check_applied
from ..generalization.round6_policy import Round6Candidate
from ..generalization.round7_policy import Round7Candidate, decisions
from .compare import assess, verify_structured
from .review import review_plan

TOKEN = "[[veilkit:feed0220feed0220feed0220feed0220:1]]"
IDENTIFIERS = (
    ("EMAIL", "audit@example.test"),
    ("PHONE", "010-0000-0000"),
    ("ACCOUNT", "123-45-678901"),
    ("RRN", "900101-1234568"),
)


def span(text, kind, value):
    start = text.index(value)
    return PiiMatch(start, start + len(value), kind)


class Round7Tests(unittest.TestCase):
    def test_operator_labels_and_entities_require_local_context(self):
        cases = (
            (
                "충청북도 공동체지원국에서 배포했다",
                "ORG",
                "공동체지원국",
                "administrative-unit",
            ),
            ("가온주식회사 공동체지원국에서 받았다", "ORG", "공동체지원국", None),
            (
                "예시군 농업기술센터 이용 안내",
                "ORG",
                "농업기술센터",
                "local-government",
            ),
            ("민간농업기술센터에서 보냈다", "ORG", "농업기술센터", None),
            ("예시구 샛별동 행정복지센터", "ADDRESS", "샛별동", "local-office-address"),
            ("예시구 샛별동 99 행정복지센터", "ADDRESS", "샛별동", None),
            ("예시시 남쪽구청 회신", "ORG", "예시시", "local-office-org"),
            ("국민연금공단 가온지사", "ORG", "가온지사", "corporation-branch"),
            ("새봄무역 가온지사", "ORG", "가온지사", None),
            ("국민연금공단\r\n가온지사", "ORG", "가온지사", None),
            ("가상민간KOTRA상사", "ORG", "KOTRA", None),
            ("KOTRA 안내", "ORG", "KOTRA", "agency-name"),
            ("성명: KOTRA", "NAME", "KOTRA", None),
            ("문서번호: 관리지원과-76142", "ADDRESS", "76142", "department-reference"),
            ("관리번호: 101동-1203", "ADDRESS", "101동-1203", None),
            ("접수번호: 오새봄-76142", "NAME", "오새봄", None),
            ("문서번호: 관리지원과-76142동", "ADDRESS", "76142", None),
            ("직함: 부장\r\n담당: 부장", "NAME", "부장", None),
        )
        for text, kind, value, reason in cases:
            with self.subTest(kind=kind, reason=reason, value=value):
                proposal = span(text, kind, value)
                self.assertEqual(
                    list(decisions(text, [proposal])), [(proposal, reason)]
                )

    def test_review_preserves_builtins_and_private_ranges_in_both_modes(self):
        text = (
            f"🧭 {TOKEN}\r\n충청북도 공동체지원국에서 문의가 왔다.\r\n"
            "새봄무역 가온지사 박별하 님, 서울시 성북구 어울길 29를 확인했다.\r\n"
            "메일 audit@example.test 전화 010-0000-0000 "
            "계좌번호: 123-45-678901 주민등록번호: 900101-1234568"
        )
        protected = [
            span(text, "NAME", "박별하"),
            span(text, "ORG", "새봄무역 가온지사"),
            span(text, "ADDRESS", "서울시 성북구 어울길 29"),
        ]
        public = span(text, "ORG", "충청북도 공동체지원국")
        candidate = Round7Candidate.__new__(Round7Candidate)
        candidate.off = DetectionPolicy(regions=("KR", "US", "UK"))
        version = "024-r7/synthetic"
        with (
            patch.object(
                Round6Candidate, "__call__", return_value=[public, *protected]
            ),
            TemporaryDirectory() as directory,
        ):
            store = SQLiteKeysetStore(f"{directory}/keys.sqlite", plaintext=True)
            for mode in ("key", "length"):
                with self.subTest(mode=mode):
                    plan = review_plan(
                        candidate, text, policy_version=version, token_mode=mode
                    )
                    verify_structured(text, plan)
                    actual = {(m.kind, m.start, m.end) for m in plan.candidates}
                    for match in (
                        *protected,
                        *(span(text, *pair) for pair in IDENTIFIERS),
                    ):
                        self.assertIn((match.kind, match.start, match.end), actual)
                    score = assess(
                        {"id": "synthetic", "text": text, "spans": [], "public": []},
                        plan,
                    )
                    self.assertEqual(score["crossed_forbidden_joins"], [])
                    self.assertNotIn((public.kind, public.start, public.end), actual)
                    approval = approve_text_review(text, plan, policy_version=version)
                    masked = apply_text_review(
                        text, approval, store, policy_version=version
                    )
                    self.assertIn(TOKEN, masked.text)
                    self.assertIn("충청북도 공동체지원국", masked.text)
                    check_applied(text, masked, mode, store)
