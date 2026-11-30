"""Tests for the dev7 builder and self-check.

Run from this directory:  python3 -m unittest -v test_check
"""
import copy
import importlib.util
import json
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _module("dev7_check_t", HERE / "check.py")
build = _module("dev7_build_t", HERE / "build.py")


def _doc(body, header="=== D7-OFF1-99 official ko LF"):
    return build.parse(f"{header}\n{body}\n")[0]


class LexiconTest(unittest.TestCase):
    def words(self, text, taken=()):
        return [w for _, _, w in check.lexicon_hits(text, list(taken))]

    def test_word_boundaries(self):
        self.assertEqual(self.words("대표는 대표적인 사례를 말했다"), ["대표"])
        self.assertEqual(self.words("주민등록표와 주민센터"), [])
        self.assertEqual(self.words("장애인 주차구역 장애 발생"), ["장애"])

    def test_longest_match_and_honorific(self):
        self.assertEqual(self.words("팀장님께 보고"), ["팀장님"])
        self.assertEqual(self.words("관리소장님께"), ["관리소장님"])
        self.assertEqual(self.words("현장대리인: 확인"), ["현장대리인"])

    def test_skips_marked_spans(self):
        self.assertEqual(self.words("전세진 씨의 전세 계약", [(0, 3)]), ["전세"])

    def test_latin_entries(self):
        self.assertEqual(self.words("PM한테 공유"), ["PM"])
        self.assertEqual(self.words("PMS 도입"), [])


class BuildTest(unittest.TestCase):
    def test_offsets_and_types(self):
        d = _doc("⟦G|마포구청⟧ ⟦P|김가온⟧ 주무관에게 ⟦C>ORG|BUG-1|doc_code⟧ 전달")
        spans = sorted(d["spans"], key=lambda s: s["start"])
        got = [(d["text"][s["start"]:s["end"]], s["type"], s["role"], s["confuses_with"]) for s in spans]
        self.assertEqual(got, [("마포구청", "PUBLIC_BODY", "preserve", "ORG"), ("김가온", "PERSON", "protect", None),
                               ("주무관", "TITLE", "preserve", "PERSON"), ("BUG-1", "CODE", "preserve", "ORG")])
        self.assertEqual(spans[2]["manual"], {"lexicon"})

    def test_crlf_and_token(self):
        d = _doc("첫 줄\n⟦E|[PERSON_1]⟧ 님", header="=== D7-OFF1-98 official ko CRLF")
        self.assertIn("\r\n", d["text"])
        tok = d["spans"][0]
        self.assertEqual((d["text"][tok["start"]:tok["end"]], tok["confuses_with"]), ("[PERSON_1]", "PERSON"))

    def test_rejects_bad_markup(self):
        with self.assertRaises(ValueError):
            _doc("⟦Q|무엇⟧")
        with self.assertRaises(ValueError):
            _doc("⟦P>ORG|김가온⟧")


class DeriveTest(unittest.TestCase):
    def test_contrast_adjacency(self):
        d = _doc("⟦G|마포구청⟧ ⟦P|김가온⟧ 주무관, ⟦O|주식회사 가온⟧ ⟦P|이다솔⟧과\n⟦P|박서하⟧")
        spans = sorted(d["spans"], key=lambda s: s["start"])
        for s in spans:
            s["reasons"] = sorted(s["manual"])
        by_text = {d["text"][s["start"]:s["end"]]: check.derive_reasons(d["text"], s, spans) for s in spans}
        self.assertTrue({"adj_public_body", "adj_title"} <= by_text["김가온"])
        self.assertIn("adj_protected", by_text["마포구청"])
        self.assertIn("adjacent_entity", by_text["이다솔"])
        self.assertIn("particle_attached", by_text["이다솔"])
        self.assertNotIn("adjacent_entity", by_text["박서하"])


class SetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus, cls.labels, cls.raw = check.load(HERE)

    def test_published_set_is_clean(self):
        self.assertEqual(check.validate(self.corpus, self.labels, self.raw), [])
        st = check.compute(self.corpus, self.labels)
        self.assertEqual([r for r in st["req"] if not r[4]], [])

    def test_build_reproduces_files(self):
        corpus, labels = build.render(build.load_sources(HERE))
        self.assertEqual(corpus, (HERE / "corpus.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(labels, (HERE / "labels.jsonl").read_text(encoding="utf-8"))

    def mutated(self, change):
        labels = copy.deepcopy(self.labels)
        change(labels)
        return check.validate(self.corpus, labels, self.raw)

    def test_detects_dropped_lexicon_label(self):
        def drop(labels):
            i = next(i for i, s in enumerate(labels) if "lexicon" in s["reasons"])
            del labels[i]
        self.assertTrue(any("lexicon word" in e for e in self.mutated(drop)))

    def test_detects_overlap_and_offset_errors(self):
        def widen(labels):
            labels[0]["end"] = labels[1]["end"]
        errs = self.mutated(widen)
        self.assertTrue(any("text mismatch" in e or "overlapping" in e for e in errs))

    def test_detects_cross_set_conflict(self):
        def retype(labels):
            s = next(s for s in labels if s["type"] == "PUBLIC_BODY")
            s["type"], s["role"], s["confuses_with"] = "ORG", "protect", None
        errs = self.mutated(retype)
        self.assertTrue(any("without context_dependent" in e for e in errs))

    def test_split_is_by_cluster_and_values_do_not_leak(self):
        split = {}
        for d in self.corpus:
            self.assertEqual(split.setdefault(d["cluster"], d["split"]), d["split"])
        docs = {d["doc_id"]: d for d in self.corpus}
        seen = {}
        for s in self.labels:
            if s["role"] == "protect":
                sp = docs[s["doc_id"]]["split"]
                self.assertEqual(seen.setdefault((s["type"], s["text"]), sp), sp, s["text"])

    def test_corpus_keys_match_calibration_loader(self):
        first = (HERE / "corpus.jsonl").read_text(encoding="utf-8").split("\n", 1)[0]
        self.assertRegex(first, r'^\{"doc_id": "D7-[A-Z]{3}\d-\d{2}", "split": "(tune|check)", ')
        self.assertEqual(list(json.loads(first)), list(check.DOC_KEYS))


if __name__ == "__main__":
    unittest.main()
