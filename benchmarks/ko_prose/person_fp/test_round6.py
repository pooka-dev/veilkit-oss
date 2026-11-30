import unittest

from ..generalization.round6_policy import decisions
from .test_round4 import match


class Round6Tests(unittest.TestCase):
    def test_place_like_names_remain_protected(self):
        for value in (
            "가온무역",
            "누리통역",
            "다솜번역",
            "한결구역",
            "나루지역",
            "가온역할",
            "서울역",
        ):
            with self.subTest(value=value):
                text = value + "에서 만났다."
                org = match(text, value, "ORG")
                self.assertEqual(list(decisions(text, [org])), [(org, org, None)])

    def test_reference_and_recipient_survive_with_gazette_notice(self):
        text = "관리번호 101동-1203, 접수번호: 김서연-0012. 서울 김민수군으로. 공고 제2026-2207호"
        protected = [
            match(text, value, kind)
            for value, kind in (
                ("101동-1203", "ADDRESS"),
                ("김서연", "NAME"),
                ("김민수", "NAME"),
            )
        ]
        notice = match(text, "2207호", "ADDRESS")
        self.assertEqual(
            list(decisions(text, [notice, *protected])),
            [
                (notice, None, "notice"),
                *((m, m, None) for m in protected),
            ],
        )

    def test_range_boundaries_do_not_join_separate_public_institutions(self):
        text = "부산대학교 제주대학교"
        first = match(text, "부산대학교", "ORG")
        second = match(text, "제주대학교", "ORG")
        crosses = match(text, text, "ORG")
        self.assertEqual(
            list(decisions(text, [second, crosses, first])),
            [
                (second, None, "school"),
                (crosses, crosses, None),
                (first, None, "school"),
            ],
        )
