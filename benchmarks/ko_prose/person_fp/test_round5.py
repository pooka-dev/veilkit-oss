import unittest
from unittest.mock import patch

from veilkit import PiiMatch, detect

from ..generalization.round5_policy import Round5Candidate, proposals
from .review import review_plan
from .round5_compare import calibration_rows
from .test_round4 import FakeParent, match


class Round5Tests(unittest.TestCase):
    def test_place_station_does_not_swallow_street_address_or_person_field(self):
        text = "장소는 서울역에서 확인했다. 주소: 서울역길 13\n이름: 서울역에서 문의"
        public = match(text, "서울역", "ORG")
        address = match(text, "서울역길 13", "ADDRESS")
        start = text.rindex("서울역")
        protected = PiiMatch(start, start + len("서울역"), "NAME")
        self.assertEqual(list(proposals(text, [public, address, protected])), [address, protected])

    def test_department_and_school_context_preserve_private_orgs(self):
        text = "구청 민원실에서 안내했다. 대구대학교와 다빛중학교가 관련 업체다. 제주대학교에 문의했다."
        private_a = match(text, "대구대학교", "ORG")
        private_b = match(text, "다빛중학교", "ORG")
        public = match(text, "제주대학교", "ORG")
        self.assertEqual(list(proposals(text, [private_a, private_b, public])), [private_a, private_b])

    def test_public_branch_does_not_swallow_adjoining_company(self):
        text = "국민건강보험공단 충주지사, 그리고 서초구청 가온정밀과 협약했다."
        public = match(text, "국민건강보험공단 충주지사", "ORG")
        private = match(text, "가온정밀", "ORG")
        self.assertEqual(list(proposals(text, [public, private])), [private])

    def test_labelled_reference_and_unlabelled_private_address(self):
        text = "문서번호 주택과-20817\n주소: 소리로 17\n진료실: 제20호"
        code_end = match(text, "20817", "ADDRESS")
        address = match(text, "소리로 17", "ADDRESS")
        room = match(text, "제20호", "ADDRESS")
        self.assertEqual(list(proposals(text, [code_end, address, room])), [address, room])

    def test_context_and_title_offsets(self):
        text = "| Panel A |\r\nFrom: Dr. Jaeho Ma\r\nCc: Taylor Courier"
        context = match(text, "Panel A", "NAME")
        titled = match(text, "Dr. Jaeho Ma\r\nCc", "NAME")
        private = match(text, "Taylor Courier", "NAME")
        actual = list(proposals(text, [context, titled, private]))
        self.assertEqual(actual, [match(text, "Jaeho Ma", "NAME"), private])

    def test_builtin_is_restored_by_review_plan(self):
        text = "주소: 늘빛로 17\n문의: review@example.test"
        builtins = detect(text, policy=FakeParent.off)
        self.assertTrue(builtins)
        with patch(
            "benchmarks.ko_prose.generalization.round5_policy.Round4Candidate",
            return_value=FakeParent(builtins),
        ):
            candidate = Round5Candidate(None)
        plan = review_plan(candidate, text, policy_version="test/r5")
        self.assertEqual(
            [PiiMatch(m.start, m.end, m.kind) for m in plan.candidates], builtins
        )

    def test_expanded_tune_partition_counts(self):
        rows = calibration_rows("tune")
        self.assertEqual(len(rows), 81)
        self.assertEqual(len({row["family"] for row in rows}), 7)
        self.assertEqual(sum(not row["spans"] for row in rows), 11)
