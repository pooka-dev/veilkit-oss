import unittest
from types import SimpleNamespace
from unittest.mock import patch

from veilkit import DetectionPolicy, PiiMatch, detect

from ..generalization.round4_policy import Round4Candidate, public_ranges
from .calibration import ignore_allowed, read_split
from .review import review_plan


def match(text, value, kind):
    start = text.index(value)
    return PiiMatch(start, start + len(value), kind)


class FakeParent:
    off = DetectionPolicy(regions=("KR", "US", "UK"))

    def __init__(self, matches):
        self.matches = matches

    def __call__(self, text):
        return self.matches


def analyze(text, matches):
    with patch(
        "benchmarks.ko_prose.generalization.round4_policy.Candidate",
        return_value=FakeParent(matches),
    ):
        candidate = Round4Candidate(None)
    plan = review_plan(candidate, text, policy_version="test/r4")
    return [PiiMatch(m.start, m.end, m.kind) for m in plan.candidates]


class Round4Tests(unittest.TestCase):
    def test_administrative_branch_and_private_neighbors(self):
        text = (
            "서울특별시 은평구청 건축과에 자료를 보냈다. "
            "담당 지새란은 빛새정밀연구원에 연락했다."
        )
        office = match(text, "서울특별시 은평구청 건축과", "ORG")
        name = match(text, "지새란", "NAME")
        private = match(text, "빛새정밀연구원", "ORG")
        self.assertEqual(analyze(text, [office, name, private]), [name, private])

    def test_particle_is_not_used_as_a_locality_suffix(self):
        for value, particle, kind in (
            ("김서연", "도", "NAME"),
            ("정다온", "시", "NAME"),
            ("가온테크", "도", "ORG"),
        ):
            with self.subTest(value=value):
                text = f"{value}{particle} 서초구청에 연락했다."
                protected = match(text, value, kind)
                office = match(text, "서초구청", "ORG")
                self.assertEqual(analyze(text, [protected, office]), [protected])

    def test_name_candidate_overrules_an_ambiguous_registered_locality(self):
        text = "제주도 서초구청에 문의했다."
        name = match(text, "제주", "NAME")
        locality = match(text, "제주도", "ORG")
        office = match(text, "서초구청", "ORG")
        self.assertEqual(list(public_ranges(text, []))[0][0], locality.start)
        self.assertEqual(list(public_ranges(text, [name]))[0][0], office.start)
        self.assertEqual(analyze(text, [name, office]), [name])

    def test_nearby_company_is_not_a_department(self):
        for private, continuation in (
            ("가온정밀", "과 협약했다."),
            ("빛누리소프트", "와 협약했다."),
            ("가온데이터실", "에 자료를 보냈다."),
            ("건축", "과 업무를 협의했다."),
        ):
            with self.subTest(private=private):
                text = f"서초구청 {private}{continuation}"
                office = match(text, "서초구청", "ORG")
                company = match(text, private, "ORG")
                self.assertEqual(analyze(text, [office, company]), [company])

    def test_short_ambiguous_person_is_not_removed(self):
        text = "민원인 환경부 씨에게 환경부가 회신했다."
        name = match(text, "환경부", "NAME")
        start = text.rindex("환경부")
        office = PiiMatch(start, start + len("환경부"), "ORG")
        self.assertEqual(analyze(text, [name, office]), [name])

    def test_long_office_fragment_does_not_affect_adjacent_person(self):
        text = (
            "개인정보보호위원회가 송무 단계를 안내했다. 참석자 위서현은 이를 확인했다."
        )
        fragment = match(text, "정보보호", "NAME")
        name = match(text, "위서현", "NAME")
        self.assertEqual(analyze(text, [fragment, name]), [name])

    def test_builtin_matching_a_public_shape_is_preserved(self):
        text = "이름: 개인정보보호위원회\n연락처: review@example.test"
        builtin = detect(text, policy=FakeParent.off)
        self.assertIn(match(text, "개인정보보호위원회", "NAME"), builtin)
        self.assertEqual(analyze(text, builtin), builtin)

    def test_calibration_reads_tune_partition_and_counts(self):
        rows = list(read_split("tune"))
        self.assertEqual(len(rows), 55)
        self.assertEqual(len({row["family"] for row in rows}), 5)
        self.assertEqual(
            sum(label == "PB" for row in rows for label, *_ in row["public"]), 72
        )

    def test_ignored_span_is_type_compatible_and_does_not_hide_public_overlaps(self):
        row = {
            "spans": [],
            "public": [("PB", 4, 8)],
            "dont_care": [("ORG_PUBLIC_CONTEXT", 0, 4)],
        }
        self.assertTrue(
            ignore_allowed(SimpleNamespace(start=1, end=3, kind="ORG"), row)
        )
        self.assertFalse(
            ignore_allowed(SimpleNamespace(start=1, end=3, kind="NAME"), row)
        )
        self.assertFalse(
            ignore_allowed(SimpleNamespace(start=1, end=5, kind="ORG"), row)
        )
