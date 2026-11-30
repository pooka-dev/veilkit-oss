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
from .round7_probes import PRIVATE_ORG_PROBES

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
    def test_preserves_private_org_adjacent_to_public_context(self):
        for text, value in PRIVATE_ORG_PROBES:
            with self.subTest(value=value, text=text):
                proposal = span(text, "ORG", value)
                self.assertEqual(list(decisions(text, [proposal])), [(proposal, None)])

    def test_education_authority_boundaries(self):
        cases = (
            ("경기도교육감 공지", "ORG", "경기도", "education-authority"),
            (
                "광주광역시 교육감에게 제출",
                "ORG",
                "광주광역시 교육감",
                "education-authority",
            ),
            ("경기도교육감 공지", "NAME", "경기도", None),
            ("경기도교육감 공지", "ORG", "경기도교육감 공지", None),
            ("공문 경기도교육감", "ORG", "공문 경기도교육감", None),
            ("새경기도교육감 공지", "ORG", "경기도", None),
            ("@경기도교육감 공지", "ORG", "경기도", None),
            ("경기도교육감연구회 공지", "ORG", "경기도", None),
            ("새봄시교육감 공지", "ORG", "새봄시", None),
            ("경기도\n교육감 공지", "ORG", "경기도", None),
            ("경기도\r\n교육감 공지", "ORG", "경기도", None),
        )
        self.assert_decisions(cases)

    def test_document_serial_boundaries(self):
        cases = (
            ("문서번호: 관리지원과-76142", "ADDRESS", "76142", "document-serial"),
            (
                "공문\r\n 생산등록번호: 회계과-123\r\n본문",
                "ADDRESS",
                "23",
                "document-serial",
            ),
            (
                "문서번호 관리지원과-76142(2026년)",
                "ADDRESS",
                "76142",
                "document-serial",
            ),
            ("문서번호: 관리지원과-76142", "NAME", "76142", None),
            ("문서번호: 관리지원과-76142", "ORG", "76142", None),
            ("문서번호: 관리지원과-76142", "ADDRESS", "과-76142", None),
            ("문서번호: 관리지원과-76142", "ADDRESS", "관리지원과", None),
            ("본문 문서번호: 관리지원과-76142", "ADDRESS", "76142", None),
            ("문서번호: 관리지원과-76142동", "ADDRESS", "76142", None),
            ("문서번호: 관리지원과-761423456", "ADDRESS", "76142", None),
            ("문서번호:\n관리지원과-76142", "ADDRESS", "76142", None),
            ("문서번호:\r\n관리지원과-76142", "ADDRESS", "76142", None),
            ("관리번호: 101동-1203", "ADDRESS", "101동-1203", None),
            ("문서번호: 101동-1203", "ADDRESS", "101동-1203", None),
            ("문서번호: 101동-1203", "ADDRESS", "1203", None),
            ("1. 관련: 관리지원과-76142", "ADDRESS", "76142", None),
        )
        self.assert_decisions(cases)

    def assert_decisions(self, cases):
        for text, kind, value, reason in cases:
            with self.subTest(kind=kind, reason=reason, text=text):
                proposal = span(text, kind, value)
                self.assertEqual(
                    list(decisions(text, [proposal])), [(proposal, reason)]
                )

    def test_review_preserves_builtins_and_private_ranges_in_both_modes(self):
        text = (
            f"🧭 {TOKEN}\r\n충청북도교육감에게 문의가 왔다.\r\n"
            "새봄무역 가온지사 박별하 님, 서울시 성북구 어울길 29를 확인했다.\r\n"
            "메일 audit@example.test 전화 010-0000-0000 "
            "계좌번호: 123-45-678901 주민등록번호: 900101-1234568"
        )
        protected = [
            span(text, "NAME", "박별하"),
            span(text, "ORG", "새봄무역 가온지사"),
            span(text, "ADDRESS", "서울시 성북구 어울길 29"),
        ]
        public = span(text, "ORG", "충청북도교육감")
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
                    self.assertIn("충청북도교육감", masked.text)
                    check_applied(text, masked, mode, store)
