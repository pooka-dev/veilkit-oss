"""Tests for the v3-dev calibration set self-check.

Run from this directory:  python3 -m unittest -v test_check
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

import check

HERE = Path(__file__).resolve().parent
HAS_DATA = (HERE / "corpus.jsonl").exists() and (HERE / "labels.jsonl").exists()


def make(doc_id, text, spans, split="tune", genre="official", lang="ko", newline="LF"):
    """Build one corpus row and its labels; spans are (type, role, confuses_with, start, end, manual)."""
    cluster = check.DOC_ID_RE.match(doc_id).group(1)
    doc = {"doc_id": doc_id, "split": split, "cluster": cluster, "author": "A", "genre": genre, "lang": lang,
           "length_bin": "S", "char_len": len(text), "newline": newline, "text": text}
    raw = [{"type": t, "role": r, "confuses_with": cw, "start": a, "end": b, "reasons": sorted(m)}
           for t, r, cw, a, b, m in sorted(spans, key=lambda x: x[3])]
    labels = []
    for i, s in enumerate(raw, 1):
        auto = check.derive_reasons(text, s, raw)
        seg = text[s["start"]:s["end"]]
        labels.append({"doc_id": doc_id, "span_id": f"{doc_id}#{i:03d}", "type": s["type"], "role": s["role"],
                       "confuses_with": s["confuses_with"],
                       "reasons": check.ordered_reasons(set(s["reasons"]), auto), "pair_id": None,
                       "line": "cross_line" if "\n" in seg else "inline", "newline": newline,
                       "start": s["start"], "end": s["end"], "text": seg, "components": []})
    return doc, labels


def span(text, needle, typ, role="protect", cw=None, manual=(), nth=0):
    start = -1
    for _ in range(nth + 1):
        start = text.index(needle, start + 1)
    return (typ, role, cw, start, start + len(needle), set(manual))


BASE_TEXT = ("민원 처리 안내입니다. 서울특별시청 민원과 홍길순 주무관이 접수했고, "
             "신청인은 마포구 솔내길 41-3에 사는 남궁하람 씨입니다. 이후 일정은 다시 알려 드립니다.")


def base_doc(doc_id="V3D-AAA-01", **kw):
    t = BASE_TEXT
    return make(doc_id, t, [span(t, "서울특별시청", "PB", "preserve", "ORG"),
                            span(t, "홍길순", "PERSON"),
                            span(t, "마포구 솔내길 41-3", "ADDRESS"),
                            span(t, "남궁하람", "PERSON")], **kw)


class DeriveReasonsTest(unittest.TestCase):
    def setUp(self):
        self.doc, self.labels = base_doc()
        self.by_text = {s["text"]: set(s["reasons"]) for s in self.labels}

    def test_pb_near_and_title(self):
        self.assertTrue({"pb_near", "title_attached"} <= self.by_text["홍길순"])

    def test_address_subject_and_compound_surname(self):
        r = self.by_text["남궁하람"]
        self.assertIn("address_near", r)
        self.assertIn("compound_surname", r)
        self.assertIn("honorific_attached", r)
        self.assertIn("person_near", self.by_text["마포구 솔내길 41-3"])

    def test_common_surname_single_given_and_particle(self):
        t = "회의 결과는 김산이 정리해서 공유하기로 했습니다."
        _, labels = make("V3D-AAA-02", t, [span(t, "김산", "PERSON")])
        self.assertEqual(set(labels[0]["reasons"]), {"single_given", "particle_attached"})

    def test_table_list_and_cross_line(self):
        t = "| 1 | 이수 | 총무 |\n- 담당: 박서\n연 대리"
        _, labels = make("V3D-AAA-03", t, [span(t, "이수", "PERSON"), span(t, "박서\n연", "PERSON")])
        self.assertIn("table_cell", labels[0]["reasons"])
        self.assertTrue({"list_item", "cross_line", "title_attached"} <= set(labels[1]["reasons"]))

    def test_given_only_skips_surname_reasons(self):
        t = "어제 도윤이가 자료를 보냈다고 합니다."
        _, labels = make("V3D-AAA-04", t, [span(t, "도윤", "PERSON", manual={"given_only"})])
        self.assertEqual(set(labels[0]["reasons"]), {"given_only", "particle_attached"})


class ValidateTest(unittest.TestCase):
    def assertError(self, corpus, labels, fragment):
        errors = check.validate(corpus, labels)
        self.assertTrue(any(fragment in e for e in errors), errors)

    def test_clean_fixture_passes(self):
        doc, labels = base_doc()
        self.assertEqual(check.validate([doc], labels), [])

    def test_text_mismatch(self):
        doc, labels = base_doc()
        labels[1]["text"] = "홍길동"
        self.assertError([doc], labels, "text mismatch")

    def test_overlap(self):
        doc, labels = base_doc()
        labels[0]["end"] = labels[1]["start"] + 1
        labels[0]["text"] = doc["text"][labels[0]["start"]:labels[0]["end"]]
        self.assertError([doc], labels, "overlapping spans")

    def test_cluster_in_two_splits(self):
        d1, l1 = base_doc("V3D-AAA-01")
        d2, l2 = base_doc("V3D-AAA-02", split="check")
        d2["text"] = d2["text"].replace("민원 처리", "민원 결과")
        self.assertError([d1, d2], l1 + l2, "more than one split")

    def test_cluster_with_two_authors(self):
        d1, l1 = base_doc("V3D-AAA-01")
        d2, l2 = base_doc("V3D-AAA-02")
        d2["text"] = d2["text"].replace("민원 처리", "민원 결과")
        d2["author"] = "B"
        self.assertError([d1, d2], l1 + l2, "more than one author")

    def test_unsafe_pattern(self):
        doc, labels = base_doc()
        doc["text"] = doc["text"].replace("다시 알려", "010-1234-5678로 알려")
        doc["char_len"] = len(doc["text"])
        self.assertError([doc], labels, "mobile phone")

    def test_tampered_derived_reason(self):
        doc, labels = base_doc()
        labels[1]["reasons"] = [r for r in labels[1]["reasons"] if r != "pb_near"]
        self.assertError([doc], labels, "derived reasons")

    def test_unlabeled_repeat(self):
        t = "홍길순 주무관이 접수했고 홍길순 주무관이 회신했습니다. 다른 기록은 없습니다."
        doc, labels = make("V3D-AAA-05", t, [span(t, "홍길순", "PERSON")])
        self.assertError([doc], labels, "unlabeled repeat")

    def test_unlabeled_placeholder(self):
        t = "앞선 회신에서 [PERSON_1] 님이 요청한 자료를 다시 보냅니다. 확인 부탁드립니다."
        doc, labels = make("V3D-AAA-06", t, [])
        self.assertError([doc], labels, "is not labeled")

    def test_existing_token_kind(self):
        t = "앞선 회신에서 [ORG_2]가 요청한 자료를 다시 보냅니다. 확인 부탁드립니다."
        doc, labels = make("V3D-AAA-07", t, [span(t, "[ORG_2]", "EXISTING_TOKEN", "preserve", "PERSON")])
        self.assertError([doc], labels, "token kind")

    def test_dont_care_person_needs_reason(self):
        t = "감사팀 천 팀장이 영상을 확인하기로 했습니다. 결과는 다음 주에 공유합니다."
        doc, labels = make("V3D-AAA-08", t, [span(t, "천", "PERSON", "dont_care")])
        self.assertError([doc], labels, "surname_only or masked")

    def test_crlf_document(self):
        t = "참석자 명단\r\n- 홍길순 대리\r\n- 이수 주임\r\n회의 장소는 본관 2층 소회의실이며 자료는 회의 전날까지 공유합니다."
        doc, labels = make("V3D-AAA-09", t, [span(t, "홍길순", "PERSON"), span(t, "이수", "PERSON")],
                           newline="CRLF")
        self.assertEqual(check.validate([doc], labels), [])
        doc["text"] = doc["text"].replace("\r\n회의", "\n회의")
        doc["char_len"] = len(doc["text"])
        self.assertError([doc], labels, "bare LF")


class DiversityTest(unittest.TestCase):
    def test_masked_repeats_count_as_one_frame(self):
        t1 = "담당자 홍길순 주무관에게 문의하십시오.\n기간은 12월 5일까지입니다."
        t2 = "담당자 이수 주무관에게 문의하십시오.\n기간은 12월 9일까지입니다."
        d1, l1 = make("V3D-AAA-01", t1, [span(t1, "홍길순", "PERSON")])
        d2, l2 = make("V3D-AAA-02", t2, [span(t2, "이수", "PERSON")])
        by = {"V3D-AAA-01": l1, "V3D-AAA-02": l2}
        div = check.diversity([d1, d2], by)
        self.assertEqual((div["sentences"], div["unique_frames"], div["max_frame_repeat"]), (4, 2, 2))


class AgreementTest(unittest.TestCase):
    REF = "=== V3D-AAA-01 official ko LF\n담당 ⟦P|홍길순⟧ 주무관, 주소 ⟦A|마포구 솔내길 41-3⟧\n"
    OTHER = "=== V3D-AAA-01 official ko LF\n담당 ⟦P|홍길순⟧ 주무관, 주소 마포구 ⟦A|솔내길 41-3⟧\n"

    def setUp(self):
        try:
            import agreement
        except ImportError:
            self.skipTest("agreement.py not present")
        self.agreement = agreement

    def test_boundary_difference_is_overlap_not_exact(self):
        res = self.agreement.compare(self.REF, self.OTHER)
        self.assertEqual(res["exact"][("PERSON", "protect")], 1)
        self.assertEqual(res["exact"][("ADDRESS", "protect")], 0)
        self.assertEqual(res["overlap"][("ADDRESS", "protect")], 1)
        self.assertEqual(len(res["diffs"]), 2)

    def test_text_change_is_rejected(self):
        with self.assertRaises(ValueError):
            self.agreement.compare(self.REF, self.OTHER.replace("주무관", "주사"))

    def test_results_md_is_current(self):
        path = HERE / "agreement" / "RESULTS.md"
        if not path.exists():
            self.skipTest("agreement results not present")
        self.assertEqual(self.agreement.render(self.agreement.run()), path.read_text(encoding="utf-8"))


@unittest.skipUnless(HAS_DATA, "committed set not present")
class CommittedSetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus, cls.labels, cls.raw = check.load(HERE)

    def test_set_is_valid(self):
        self.assertEqual(check.validate(self.corpus, self.labels, self.raw) + check.check_paths(HERE), [])

    def test_required_minimums_are_met(self):
        st = check.compute(copy.deepcopy(self.corpus), copy.deepcopy(self.labels))
        self.assertEqual([r for r in st["req"] if not r[4]], [])

    def test_readme_stats_are_current(self):
        readme = HERE / "README.ko.md"
        if not readme.exists():
            self.skipTest("README.ko.md not present")
        st = check.compute(copy.deepcopy(self.corpus), copy.deepcopy(self.labels))
        text = readme.read_text(encoding="utf-8")
        self.assertEqual(check.splice_readme(text, check.render_stats(st, HERE)), text)

    def test_build_reproduces_committed_files(self):
        if not (HERE / "build.py").exists() or not (HERE / "source.txt").exists():
            self.skipTest("build inputs not present")
        import build
        corpus, labels = build.render(build.load_sources(HERE))
        self.assertEqual(corpus, (HERE / "corpus.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(labels, (HERE / "labels.jsonl").read_text(encoding="utf-8"))

    def test_main_exit_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            for name in ("corpus.jsonl", "labels.jsonl"):
                (out / name).write_text((HERE / name).read_text(encoding="utf-8"), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(check.main(["--dir", str(out)]), 0)
            rows = [json.loads(x) for x in (out / "labels.jsonl").read_text(encoding="utf-8").splitlines()]
            rows[0]["start"] += 1
            (out / "labels.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                                              encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                self.assertEqual(check.main(["--dir", str(out)]), 1)
            self.assertIn("text mismatch", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
