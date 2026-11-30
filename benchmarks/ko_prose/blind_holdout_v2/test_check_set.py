"""Tests for the blind holdout v2 self-check.

Run from this directory:  python3 -m unittest -v test_check_set
"""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

import build_set
import check_set

HERE = Path(__file__).resolve().parent


def _load():
    return check_set.load(HERE)


class CommittedSetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus, cls.labels, cls.raw = _load()

    def test_set_is_valid(self):
        self.assertEqual(check_set.validate(self.corpus, self.labels, self.raw), [])

    def test_required_denominators_are_met(self):
        st = check_set.compute(copy.deepcopy(self.corpus), copy.deepcopy(self.labels))
        unmet = [r for r in st["req"] if not r[4]]
        self.assertEqual(unmet, [])

    def test_stats_md_is_current(self):
        st = check_set.compute(copy.deepcopy(self.corpus), copy.deepcopy(self.labels))
        expected = check_set.render_stats(st, HERE).rstrip("\n") + "\n"
        self.assertEqual((HERE / "STATS.md").read_text(encoding="utf-8"), expected)

    def test_build_is_reproducible(self):
        with tempfile.TemporaryDirectory() as tmp:
            build_set.build(Path(tmp))
            for name in ("corpus.jsonl", "labels.jsonl"):
                self.assertEqual((Path(tmp) / name).read_bytes(), (HERE / name).read_bytes(), name)

    def test_crlf_and_lf_survive_jsonl_round_trip(self):
        crlf = [d for d in self.corpus if d["newline"] == "CRLF"]
        lf = [d for d in self.corpus if d["newline"] == "LF"]
        self.assertTrue(crlf and lf)
        for d in crlf:
            self.assertEqual(d["text"].count("\r\n"), d["text"].count("\n"))
        for d in lf:
            self.assertNotIn("\r", d["text"])
        raw = (HERE / "corpus.jsonl").read_bytes()
        self.assertNotIn(b"\r", raw)
        self.assertIn(b"\\r\\n", raw)

    def test_cross_line_spans_cover_line_breaks_in_both_styles(self):
        xl = [s for s in self.labels if s["line"] == "cross_line"]
        styles = {s["newline"] for s in xl}
        self.assertEqual(styles, {"LF", "CRLF"})
        for s in xl:
            if s["newline"] == "CRLF":
                self.assertIn("\r\n", s["text"])
            else:
                self.assertNotIn("\r", s["text"])

    def test_offsets_are_code_points(self):
        docs = {d["doc_id"]: d for d in self.corpus}
        non_bmp = [s for s in self.labels if "adj_non_bmp" in s["reasons"]]
        self.assertTrue(non_bmp)
        for s in non_bmp:
            text = docs[s["doc_id"]]["text"]
            self.assertEqual(text[s["start"]:s["end"]], s["text"])
            around = text[max(s["start"] - 1, 0):s["start"]] + text[s["end"]:s["end"] + 1]
            self.assertTrue(any(ord(c) > 0xFFFF for c in around))


class ValidatorDetectsDefectsTest(unittest.TestCase):
    def setUp(self):
        corpus, labels, raw = _load()
        self.corpus = copy.deepcopy(corpus)
        self.labels = copy.deepcopy(labels)
        self.raw = raw

    def errors(self, raw=None):
        return check_set.validate(self.corpus, self.labels, raw)

    def assertErrorContains(self, fragment, raw=None):
        errs = self.errors(raw)
        self.assertTrue(any(fragment in e for e in errs), f"{fragment!r} not in {errs[:5]}")

    def _span(self, pred=lambda s: True):
        return next(s for s in self.labels if pred(s))

    def test_out_of_range(self):
        s = self._span()
        s["end"] = 10 ** 6
        self.assertErrorContains("outside document")

    def test_text_mismatch(self):
        s = self._span()
        s["text"] = s["text"] + "x"
        self.assertErrorContains("text mismatch")

    def test_overlap(self):
        a = self._span()
        b = next(s for s in self.labels if s["doc_id"] == a["doc_id"] and s is not a)
        b_text = next(d for d in self.corpus if d["doc_id"] == a["doc_id"])["text"]
        b["start"] = a["start"]
        b["end"] = a["end"] + 1 if a["end"] < len(b_text) else a["end"]
        b["text"] = b_text[b["start"]:b["end"]]
        self.assertErrorContains("overlapping spans")

    def test_duplicate_range(self):
        a = self._span()
        dup = dict(a, span_id=a["span_id"][:-3] + "999", type="CONTEXT", role="preserve",
                   confuses_with="ADDRESS", components=[], reasons=[])
        self.labels.append(dup)
        self.assertErrorContains("share range")

    def test_duplicate_span_id(self):
        self.labels.append(copy.deepcopy(self.labels[0]))
        self.assertErrorContains("duplicate span_id")

    def test_missing_field(self):
        del self.labels[0]["role"]
        self.assertErrorContains("label field 'role'")

    def test_bad_role(self):
        self.labels[0]["role"] = "mask"
        self.assertErrorContains("bad role")

    def test_unknown_reason(self):
        self.labels[0]["reasons"] = ["made_up"]
        self.assertErrorContains("unknown reasons")

    def test_component_outside_span(self):
        s = self._span(lambda s: s["components"])
        s["components"][0]["end"] = s["end"] + 5
        self.assertErrorContains("outside span")

    def test_preserve_without_confusion_target(self):
        s = self._span(lambda s: s["role"] == "preserve")
        s["confuses_with"] = None
        self.assertErrorContains("confuses_with")

    def test_stray_cr_in_lf_document(self):
        d = next(d for d in self.corpus if d["newline"] == "LF")
        d["text"] = d["text"].replace("\n", "\r\n", 1)
        self.assertErrorContains("CR found in LF document")

    def test_bare_lf_in_crlf_document(self):
        d = next(d for d in self.corpus if d["newline"] == "CRLF")
        d["text"] = d["text"].replace("\r\n", "\n", 1)
        self.assertErrorContains("bare LF or CR")

    def test_crlf_not_escaped_in_jsonl(self):
        idx = next(i for i, d in enumerate(self.corpus) if d["newline"] == "CRLF")
        raw = list(self.raw)
        raw[idx] = raw[idx].replace("\\r\\n", "\\n")
        self.assertErrorContains("not preserved", raw)

    def test_duplicate_text(self):
        a, b = self.corpus[0], self.corpus[1]
        b["text"] = a["text"]
        b["char_len"] = len(a["text"])
        self.assertErrorContains("duplicate text")

    def test_char_len_mismatch(self):
        self.corpus[0]["char_len"] += 1
        self.assertErrorContains("char_len")

    def test_length_outside_bin(self):
        d = next(d for d in self.corpus if d["length_bin"] == "S")
        d["text"] = d["text"] + "가" * 400
        d["char_len"] = len(d["text"])
        self.assertErrorContains("outside bin")

    def test_broken_contrast_pair(self):
        s = self._span(lambda s: s["pair_id"] and s["pair_id"].startswith("CP") and s["role"] == "preserve")
        s["pair_id"] = None
        self.assertErrorContains("contrast pair")

    def test_broken_cross_line_pair(self):
        s = self._span(lambda s: s["pair_id"] and s["pair_id"].startswith("XL") and s["newline"] == "LF")
        s["newline"] = "CRLF"
        self.assertErrorContains("cross-line pair")


class JosaTest(unittest.TestCase):
    def test_josa(self):
        self.assertEqual(build_set.josa("해솔정밀", "가"), "이")
        self.assertEqual(build_set.josa("다온푸드", "가"), "가")
        self.assertEqual(build_set.josa("서울 마포구 새솔로 15", "로"), "로")
        self.assertEqual(build_set.josa("302호", "로"), "로")
        self.assertEqual(build_set.josa("123-6", "로"), "으로")
        self.assertEqual(build_set.josa("역삼동", "로"), "으로")


if __name__ == "__main__":
    unittest.main()
