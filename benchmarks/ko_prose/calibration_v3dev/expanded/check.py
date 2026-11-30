#!/usr/bin/env python3
"""Self-check and statistics for the public v3-dev calibration set.

Usage (run from this directory):
    python3 check.py                     # validate schema, split, reasons, minimums
    python3 check.py --write-readme      # also refresh the generated block in README.ko.md
    python3 check.py --against FILE ...  # count exact sentence overlap with other corpora

Exit status is non-zero when a validation error is found or a required
minimum is not met.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent

SPLITS = ("tune", "check")
AUTHORS = ("A", "B")
GENRES = ("official", "minutes", "complaint", "roster", "message", "contract", "press")
GENRE_KO = {"official": "공문·공고", "minutes": "회의록", "complaint": "민원·상담", "roster": "표·명단",
            "message": "메일·메신저", "contract": "계약·합의", "press": "보도·공시"}
LANGS = ("ko", "mixed")
BINS = {"S": (60, 299), "M": (300, 799), "L": (800, 2000)}
NEWLINES = ("LF", "CRLF")
PROTECT_TYPES = ("PERSON", "ORG", "ADDRESS")
PRESERVE_TYPES = ("PB", "CODE", "EXISTING_TOKEN")
DONT_CARE_TYPES = ("PERSON", "ORG_PUBLIC_CONTEXT")
ROLES = ("protect", "preserve", "dont_care")

MANUAL_REASONS = {"given_only", "surname_only", "masked", "public_context", "doc_code", "case_code",
                  "law_ref", "admin_code", "item_code"}
CODE_REASONS = {"doc_code", "case_code", "law_ref", "admin_code", "item_code"}
AUTO_REASONS = {"compound_surname", "rare_surname", "single_given", "english_notation",
                "particle_attached", "honorific_attached", "title_attached", "title_before",
                "pb_near", "address_near", "person_near", "table_cell", "list_item", "cross_line"}
REASONS = MANUAL_REASONS | AUTO_REASONS

COMPOUND_SURNAMES = ("남궁", "제갈", "선우", "독고", "황보", "사공", "서문", "동방")
COMPOUND_ROMAN = ("namgung", "jegal", "seonu", "sunwoo", "dokgo", "hwangbo", "sagong", "seomun")
COMMON_SURNAMES = set("김이박최정강조윤장임한오서신권황안송전홍유고문양손배백허남심")
HONORIFICS = ("씨", "님", "군", "양", "선생", "여사", "귀하", "께", "고객", "어르신", "언니", "오빠", "누나",
              "형님", "선배", "후배")
TITLES = ("과장", "대리", "부장", "차장", "팀장", "주무관", "사무관", "서기관", "주임", "실장", "본부장",
          "이사", "대표", "원장", "교수", "교사", "담당", "위원", "변호사", "세무사", "간호사", "기자",
          "소장", "국장", "계장", "반장", "사원", "연구원", "책임", "선임", "매니저", "센터장", "총무",
          "회장", "감사", "간사", "조교", "강사", "통장", "이장", "기사", "주임관", "수석", "파트장",
          "위원장", "지도사", "장학사", "건축사", "조사관", "상담사", "수간호사", "담임", "담당자", "대표자",
          "신청인", "민원인", "작성자", "보호자", "수령인", "이사장", "상무", "연구관", "경사", "법원주사",
          "작가", "박사", "임대인", "임차인", "위임인", "장학관",
          "PM", "CEO", "Manager", "Director", "Lead", "manager", "director", "lead")
LIST_MARK_RE = re.compile(r"^\s*(?:[-·•*○▪]|\d+[.)]|[①-⑳]|[가-하][.)])\s")
TOKEN_RE = re.compile(r"\[(PERSON|ORG|ADDRESS)_\d+\]")
DOC_ID_RE = re.compile(r"^V3D-([A-Z]{3}\d?)-(\d{2})$")
NEAR_PB = 20
NEAR_ADDRESS = 8

DOC_KEYS = {"doc_id": str, "split": str, "cluster": str, "author": str, "genre": str, "lang": str, "length_bin": str,
            "char_len": int, "newline": str, "text": str}
LABEL_KEYS = {"doc_id": str, "span_id": str, "type": str, "role": str, "confuses_with": (str, type(None)),
              "reasons": list, "pair_id": (str, type(None)), "line": str, "newline": str,
              "start": int, "end": int, "text": str, "components": list}

UNSAFE_PATTERNS = {
    "mobile phone": re.compile(r"01[016789][-.\s]?\d{3,4}[-.\s]?\d{4}"),
    "landline phone": re.compile(r"\b0\d{1,2}[-.)]\s?\d{3,4}[-.]\d{4}\b"),
    "resident number": re.compile(r"\d{6}\s?-\s?[1-8]\d{6}"),
    "card number": re.compile(r"\d{4}[-\s]\d{4}[-\s]\d{4}[-\s]\d{4}"),
    "email": re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),
    "url": re.compile(r"https?://"),
}
LOCAL_PATH_RE = re.compile(r"(?<![\w.])/(?:Users|home|private/tmp|tmp|var/folders)/")


# ---------------------------------------------------------------- loading


def load(directory: Path):
    corpus_lines = (directory / "corpus.jsonl").read_text(encoding="utf-8").split("\n")
    label_lines = (directory / "labels.jsonl").read_text(encoding="utf-8").split("\n")
    corpus = [json.loads(line) for line in corpus_lines if line]
    labels = [json.loads(line) for line in label_lines if line]
    return corpus, labels, [line for line in corpus_lines if line]


def _type_ok(value, expected):
    if expected is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, expected)


# ---------------------------------------------------------------- derived reasons


def _line_bounds(text: str, pos: int):
    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    return start, len(text) if end < 0 else end


def _same_line_gap(text: str, a, b):
    """Gap in characters between two spans on one line, or None."""
    lo, hi = (a, b) if a[0] <= b[0] else (b, a)
    if lo[1] > hi[0]:
        return 0
    between = text[lo[1]:hi[0]]
    if "\n" in between:
        return None
    return len(between)


def derive_reasons(text: str, span: dict, doc_spans: list[dict]) -> set[str]:
    """Reasons computed from the text and neighbouring labels; never hand-edited."""
    st, en = span["start"], span["end"]
    seg = text[st:en]
    out: set[str] = set()
    if "\n" in seg:
        out.add("cross_line")
    ls, le = _line_bounds(text, st)
    line = text[ls:le].rstrip("\r")
    if "|" in line or "\t" in line or re.search(r"\S {2,}\S", line):
        out.add("table_cell")
    if LIST_MARK_RE.match(line):
        out.add("list_item")
    if re.search(r"[A-Za-z]", seg):
        out.add("english_notation")
    typ, role = span["type"], span["role"]
    manual = set(span.get("reasons", ())) & MANUAL_REASONS

    if typ == "PERSON":
        after = text[en:en + 6]
        after_s = after.lstrip(" ")
        before = text[max(0, st - 8):st].rstrip(" ")
        if after_s.startswith(TITLES):
            out.add("title_attached")
        elif after_s.startswith(HONORIFICS):
            out.add("honorific_attached")
        elif after[:1] and re.match(r"[가-힣]", after[:1]):
            out.add("particle_attached")
        if before.endswith(TITLES):
            out.add("title_before")
        if role == "protect" and "given_only" not in manual:
            low = seg.lower()
            if re.fullmatch(r"[가-힣]{2,5}", seg):
                if seg.startswith(COMPOUND_SURNAMES) and len(seg) >= 3:
                    out.add("compound_surname")
                    if len(seg) == 3:
                        out.add("single_given")
                else:
                    if seg[0] not in COMMON_SURNAMES:
                        out.add("rare_surname")
                    if len(seg) == 2:
                        out.add("single_given")
            elif any(r in low for r in COMPOUND_ROMAN):
                out.add("compound_surname")
        for o in doc_spans:
            if o is span:
                continue
            gap = _same_line_gap(text, (st, en), (o["start"], o["end"]))
            if gap is None:
                continue
            if o["type"] == "PB" and gap <= NEAR_PB:
                out.add("pb_near")
            if o["type"] == "ADDRESS" and gap <= NEAR_ADDRESS:
                out.add("address_near")
    elif typ in ("ADDRESS", "PB"):
        limit = NEAR_ADDRESS if typ == "ADDRESS" else NEAR_PB
        for o in doc_spans:
            if o is span or o["type"] != "PERSON":
                continue
            gap = _same_line_gap(text, (st, en), (o["start"], o["end"]))
            if gap is not None and gap <= limit:
                out.add("person_near")
                break
    return out


def ordered_reasons(manual: set[str], auto: set[str]) -> list[str]:
    order = sorted(MANUAL_REASONS) + sorted(AUTO_REASONS)
    have = manual | auto
    return [r for r in order if r in have]


# ---------------------------------------------------------------- validation


def validate(corpus, labels, raw_corpus_lines=None):
    errors: list[str] = []
    docs = {}
    texts = {}
    cluster_split: dict[str, set] = defaultdict(set)
    cluster_author: dict[str, set] = defaultdict(set)
    for d in corpus:
        did = d.get("doc_id", "?")
        bad = False
        for k, t in DOC_KEYS.items():
            if k not in d or not _type_ok(d[k], t):
                errors.append(f"{did}: corpus field {k!r} missing or wrong type")
                bad = True
        if set(d) - set(DOC_KEYS):
            errors.append(f"{did}: unexpected corpus fields {sorted(set(d) - set(DOC_KEYS))}")
        if bad:
            continue
        m = DOC_ID_RE.match(did)
        if not m:
            errors.append(f"{did}: bad doc_id format")
        elif m.group(1) != d["cluster"]:
            errors.append(f"{did}: doc_id cluster {m.group(1)} != cluster {d['cluster']}")
        if did in docs:
            errors.append(f"{did}: duplicate doc_id")
        docs[did] = d
        if d["split"] not in SPLITS:
            errors.append(f"{did}: bad split {d['split']!r}")
        cluster_split[d["cluster"]].add(d["split"])
        cluster_author[d["cluster"]].add(d["author"])
        if d["author"] not in AUTHORS:
            errors.append(f"{did}: bad author {d['author']!r}")
        if d["genre"] not in GENRES:
            errors.append(f"{did}: bad genre {d['genre']!r}")
        if d["lang"] not in LANGS:
            errors.append(f"{did}: bad lang {d['lang']!r}")
        text = d["text"]
        if d["lang"] == "mixed" and not re.search(r"[A-Za-z]{2}", text):
            errors.append(f"{did}: mixed document has no Latin word")
        if d["length_bin"] not in BINS:
            errors.append(f"{did}: bad length_bin {d['length_bin']!r}")
        else:
            lo, hi = BINS[d["length_bin"]]
            if not lo <= len(text) <= hi:
                errors.append(f"{did}: length {len(text)} outside bin {d['length_bin']}")
        if d["char_len"] != len(text):
            errors.append(f"{did}: char_len {d['char_len']} != len(text) {len(text)}")
        if d["newline"] == "LF":
            if "\r" in text:
                errors.append(f"{did}: CR found in LF document")
        elif d["newline"] == "CRLF":
            if text.count("\r\n") != text.count("\n") or text.count("\r") != text.count("\n"):
                errors.append(f"{did}: CRLF document has bare LF or CR")
            if "\r\n" not in text:
                errors.append(f"{did}: CRLF document has no line break")
        else:
            errors.append(f"{did}: bad newline {d['newline']!r}")
        if text != text.strip():
            errors.append(f"{did}: document has leading or trailing whitespace")
        for name, rx in UNSAFE_PATTERNS.items():
            if rx.search(text):
                errors.append(f"{did}: text contains a {name} pattern")
        if text in texts:
            errors.append(f"{did}: duplicate text of {texts[text]}")
        texts[text] = did
    for cluster, splits in cluster_split.items():
        if len(splits) != 1:
            errors.append(f"cluster {cluster}: documents in more than one split {sorted(splits)}")
        if len(cluster_author[cluster]) != 1:
            errors.append(f"cluster {cluster}: documents by more than one author")
    if raw_corpus_lines is not None:
        for line in raw_corpus_lines:
            if "\r" in line:
                errors.append("corpus.jsonl contains an unescaped CR")
                break

    span_ids = set()
    per_doc = defaultdict(list)
    for s in labels:
        sid = s.get("span_id", "?")
        bad = False
        for k, t in LABEL_KEYS.items():
            if k not in s or not _type_ok(s[k], t):
                errors.append(f"{sid}: label field {k!r} missing or wrong type")
                bad = True
        if set(s) - set(LABEL_KEYS):
            errors.append(f"{sid}: unexpected label fields {sorted(set(s) - set(LABEL_KEYS))}")
        if bad:
            continue
        if sid in span_ids:
            errors.append(f"{sid}: duplicate span_id")
        span_ids.add(sid)
        d = docs.get(s["doc_id"])
        if d is None:
            errors.append(f"{sid}: unknown doc_id {s['doc_id']}")
            continue
        if not re.match(rf"^{re.escape(s['doc_id'])}#\d{{3}}$", sid):
            errors.append(f"{sid}: span_id does not match doc_id")
        text = d["text"]
        st, en = s["start"], s["end"]
        if not (0 <= st < en <= len(text)):
            errors.append(f"{sid}: range [{st},{en}) outside document of length {len(text)}")
            continue
        seg = text[st:en]
        if seg != s["text"]:
            errors.append(f"{sid}: text mismatch {s['text']!r} != {seg!r}")
        if seg != seg.strip():
            errors.append(f"{sid}: span has leading or trailing whitespace")
        role, typ, cw = s["role"], s["type"], s["confuses_with"]
        reasons = set(s["reasons"])
        if role == "protect":
            if typ not in PROTECT_TYPES:
                errors.append(f"{sid}: bad protect type {typ}")
            if cw is not None:
                errors.append(f"{sid}: protect span must have confuses_with null")
        elif role == "preserve":
            if typ not in PRESERVE_TYPES:
                errors.append(f"{sid}: bad preserve type {typ}")
            if cw not in PROTECT_TYPES:
                errors.append(f"{sid}: preserve span needs confuses_with in {PROTECT_TYPES}")
            if typ == "CODE" and not reasons & CODE_REASONS:
                errors.append(f"{sid}: CODE span needs one of {sorted(CODE_REASONS)}")
            if typ == "EXISTING_TOKEN":
                tm = TOKEN_RE.fullmatch(seg)
                if not tm:
                    errors.append(f"{sid}: EXISTING_TOKEN text is not a placeholder token")
                elif cw != tm.group(1):
                    errors.append(f"{sid}: EXISTING_TOKEN confuses_with {cw} != token kind {tm.group(1)}")
        elif role == "dont_care":
            if typ not in DONT_CARE_TYPES:
                errors.append(f"{sid}: bad dont_care type {typ}")
            if typ == "PERSON":
                if cw is not None:
                    errors.append(f"{sid}: dont_care PERSON must have confuses_with null")
                if not reasons & {"surname_only", "masked"}:
                    errors.append(f"{sid}: dont_care PERSON needs surname_only or masked")
            elif cw != "ORG":
                errors.append(f"{sid}: ORG_PUBLIC_CONTEXT must have confuses_with ORG")
        else:
            errors.append(f"{sid}: bad role {role!r}")
        unknown = reasons - REASONS
        if unknown:
            errors.append(f"{sid}: unknown reasons {sorted(unknown)}")
        if len(reasons) != len(s["reasons"]):
            errors.append(f"{sid}: duplicate reasons")
        if s["line"] != ("cross_line" if "\n" in seg else "inline"):
            errors.append(f"{sid}: line tag {s['line']} disagrees with text")
        if s["newline"] != d["newline"]:
            errors.append(f"{sid}: newline tag {s['newline']} != document {d['newline']}")
        if s["pair_id"] is not None:
            errors.append(f"{sid}: this set has no contrast pairs; pair_id must be null")
        if s["components"]:
            errors.append(f"{sid}: components are not annotated in this set")
        per_doc[s["doc_id"]].append(s)

    for did, spans in per_doc.items():
        text = docs[did]["text"]
        spans_sorted = sorted(spans, key=lambda s: (s["start"], s["end"]))
        for a, b in zip(spans_sorted, spans_sorted[1:]):
            if b["start"] < a["end"]:
                errors.append(f"{did}: overlapping spans {a['span_id']} and {b['span_id']}")
        expected_ids = [f"{did}#{i:03d}" for i in range(1, len(spans) + 1)]
        if [s["span_id"] for s in spans_sorted] != expected_ids:
            errors.append(f"{did}: span_ids are not numbered in text order from #001")
        for s in spans:
            auto = derive_reasons(text, s, spans)
            have = set(s["reasons"]) & AUTO_REASONS
            if auto != have:
                errors.append(f"{s['span_id']}: derived reasons {sorted(auto)} != recorded {sorted(have)}")
        covered = [(s["start"], s["end"], s["type"]) for s in spans]
        for s in spans:
            if s["type"] in ("CODE",) or len(s["text"]) < 2:
                continue
            for m in re.finditer(re.escape(s["text"]), text):
                if not any(a <= m.start() and m.end() <= b and (t == s["type"] or (a, b) != (m.start(), m.end()))
                           for a, b, t in covered):
                    errors.append(f"{did}: unlabeled repeat of {s['type']} {s['text']!r} at {m.start()}")
    for did, d in docs.items():
        spans = per_doc.get(did, [])
        for m in TOKEN_RE.finditer(d["text"]):
            if not any(s["start"] == m.start() and s["end"] == m.end() and s["type"] == "EXISTING_TOKEN"
                       for s in spans):
                errors.append(f"{did}: placeholder {m.group(0)} at {m.start()} is not labeled")
    return errors


def check_paths(directory: Path) -> list[str]:
    errors = []
    for p in sorted(directory.iterdir()):
        if p.is_file() and p.suffix in (".py", ".md", ".jsonl", ".txt"):
            if LOCAL_PATH_RE.search(p.read_text(encoding="utf-8")):
                errors.append(f"{p.name}: contains a local absolute path")
    return errors


# ---------------------------------------------------------------- diversity


SENT_SPLIT_RE = re.compile(r"(?<=[.!?。])\s+|\r?\n+")


def masked_text(text: str, spans: list[dict]) -> str:
    out = text
    for s in sorted(spans, key=lambda s: s["start"], reverse=True):
        out = out[:s["start"]] + f"<{s['type']}>" + out[s["end"]:]
    return out


def _norm_sentence(s: str) -> str:
    s = re.sub(r"\d", "0", s)
    s = LIST_MARK_RE.sub("", s)
    s = s.replace("|", " ").replace("\t", " ")
    return re.sub(r"\s+", " ", s).strip()


def sentences(text: str, spans: list[dict]):
    return [n for n in (_norm_sentence(x) for x in SENT_SPLIT_RE.split(masked_text(text, spans)))
            if len(n) >= 6 and re.search(r"[가-힣A-Za-z]", n)]


def diversity(docs: list[dict], by_doc: dict) -> dict:
    frames: Counter = Counter()
    trigrams: Counter = Counter()
    ctx: Counter = Counter()
    for d in docs:
        spans = by_doc.get(d["doc_id"], [])
        for sent in sentences(d["text"], spans):
            frames[sent] += 1
            toks = sent.split(" ")
            for i in range(len(toks) - 2):
                trigrams[tuple(toks[i:i + 3])] += 1
        m = masked_text(d["text"], spans)
        for mm in re.finditer(r"<PERSON>", m):
            left = _norm_sentence(m[max(0, mm.start() - 4):mm.start()])
            right = _norm_sentence(m[mm.end():mm.end() + 4])
            ctx[(left, right)] += 1
    total = sum(frames.values())
    tri_total = sum(trigrams.values())
    ctx_total = sum(ctx.values())
    return {
        "sentences": total,
        "unique_frames": len(frames),
        "frame_ratio": len(frames) / total if total else 0.0,
        "max_frame_repeat": max(frames.values()) if frames else 0,
        "trigram_ratio": len(trigrams) / tri_total if tri_total else 0.0,
        "person_contexts": ctx_total,
        "person_context_ratio": len(ctx) / ctx_total if ctx_total else 0.0,
    }


# ---------------------------------------------------------------- statistics


def _focus(s: dict) -> list[str]:
    r = set(s["reasons"])
    out = []
    if s["type"] == "PB":
        out.append("pb")
    if s["type"] == "PERSON" and s["role"] == "protect":
        if r & {"pb_near"}:
            out.append("pb_person")
        if r & {"compound_surname", "rare_surname", "single_given"}:
            out.append("rare_name")
        if "address_near" in r:
            out.append("address_subject")
        if r & {"particle_attached", "honorific_attached", "title_attached", "title_before"}:
            out.append("attached")
    if "english_notation" in r:
        out.append("english")
    if r & {"table_cell", "list_item", "cross_line"}:
        out.append("table_list")
    return out


FOCUS_KO = {
    "pb": "PB(공공기관 공식명) 구간",
    "pb_person": "PB 20자 이내 PERSON",
    "rare_name": "드문 성·복성·외자 PERSON",
    "address_subject": "주소 8자 이내 PERSON(주소 옆 주어)",
    "attached": "조사·호칭·직함 결합 PERSON",
    "english": "영문 표기 구간",
    "table_list": "표·목록·줄 걸침 구간",
}
FOCUS_MIN = {"pb": 15, "pb_person": 10, "rare_name": 10, "address_subject": 6, "attached": 20,
             "english": 8, "table_list": 10}
LENGTH_MIN = {"M": 10, "L": 5}
AUTHOR_MIN_DOCS = 15
RARE_SHARE_GAP = 10


def _rare_share(focus: Counter, types: Counter) -> float:
    n = types[("protect", "PERSON")]
    return 100 * focus["rare_name"] / n if n else 0.0


def compute(corpus, labels):
    docs = {d["doc_id"]: d for d in corpus}
    by_doc = defaultdict(list)
    for s in labels:
        by_doc[s["doc_id"]].append(s)
    req = []

    def need(section, name, minimum, actual):
        req.append((section, name, "≥" + str(minimum), actual, actual >= minimum))

    clusters = sorted({d["cluster"] for d in corpus})
    split_of = {d["cluster"]: d["split"] for d in corpus}
    check_docs = sum(d["split"] == "check" for d in corpus)
    need("분할", "총 문서", 120, len(corpus))
    need("분할", "문서 군집", 8, len(clusters))
    need("분할", "점검 분할 문서 비율(%)", 50, round(100 * check_docs / len(corpus)) if corpus else 0)
    for sp in SPLITS:
        need("분할", f"{sp} 군집", 3, sum(split_of[c] == sp for c in clusters))
    value_splits = defaultdict(set)
    for s in labels:
        if s["role"] == "protect" and s["doc_id"] in docs:
            value_splits[(s["type"], s["text"])].add(docs[s["doc_id"]]["split"])
    shared = sum(len(v) > 1 for v in value_splits.values())
    req.append(("분할", "tune·check 공유 보호 값(PERSON·ORG·ADDRESS)", "=0", shared, shared == 0))

    rows = {}
    for sp in SPLITS:
        sp_docs = [d for d in corpus if d["split"] == sp]
        sp_ids = {d["doc_id"] for d in sp_docs}
        sp_labels = [s for s in labels if s["doc_id"] in sp_ids]
        focus = Counter(f for s in sp_labels for f in _focus(s))
        typ = Counter((s["role"], s["type"]) for s in sp_labels)
        neg_docs = sum(not any(s["role"] == "protect" for s in by_doc.get(i, [])) for i in sp_ids)
        rows[sp] = {"docs": len(sp_docs), "labels": len(sp_labels), "focus": focus, "types": typ,
                    "neg_docs": neg_docs,
                    "mixed_docs": sum(d["lang"] == "mixed" for d in sp_docs),
                    "crlf_docs": sum(d["newline"] == "CRLF" for d in sp_docs),
                    "genres": Counter(d["genre"] for d in sp_docs),
                    "bins": Counter(d["length_bin"] for d in sp_docs),
                    "authors": Counter(d["author"] for d in sp_docs),
                    "author_person": Counter(docs[s["doc_id"]]["author"] for s in sp_labels
                                             if s["type"] == "PERSON" and s["role"] == "protect"),
                    "rare_share": _rare_share(focus, typ),
                    "diversity": diversity(sp_docs, by_doc)}
        for b, minimum in LENGTH_MIN.items():
            need("길이", f"{sp} 길이 {b} 문서", minimum, rows[sp]["bins"][b])
        for a in AUTHORS:
            need("작성자", f"{sp} 작성자 {a} 문서", AUTHOR_MIN_DOCS, rows[sp]["authors"][a])
        for f, minimum in FOCUS_MIN.items():
            need("중점 분포", f"{sp} {FOCUS_KO[f]}", minimum, focus[f])
        need("중점 분포", f"{sp} 한·영 혼용 문서", 8, rows[sp]["mixed_docs"])
        need("중점 분포", f"{sp} 보호 구간 없는 문서", 5, neg_docs)
        need("유형", f"{sp} PERSON 보호", 40, typ[("protect", "PERSON")])
        need("유형", f"{sp} ORG 보호", 15, typ[("protect", "ORG")])
        need("유형", f"{sp} ADDRESS 보호", 10, typ[("protect", "ADDRESS")])
        need("유형", f"{sp} CODE 보존", 8, typ[("preserve", "CODE")])
        need("유형", f"{sp} EXISTING_TOKEN 보존", 5, typ[("preserve", "EXISTING_TOKEN")])
        need("유형", f"{sp} don't-care", 5, typ[("dont_care", "PERSON")] + typ[("dont_care", "ORG_PUBLIC_CONTEXT")])
        need("다양성", f"{sp} 고유 문장 틀 비율(%)", 90, round(100 * rows[sp]["diversity"]["frame_ratio"]))
    gap = abs(rows["tune"]["rare_share"] - rows["check"]["rare_share"])
    req.append(("중점 분포", "tune·check 드문 성 PERSON 비율 차(%p)", f"≤{RARE_SHARE_GAP}", round(gap, 1),
                gap <= RARE_SHARE_GAP))
    cl_rows = []
    for c in clusters:
        cd = [d for d in corpus if d["cluster"] == c]
        cl_rows.append((c, split_of[c], cd[0]["author"], Counter(d["genre"] for d in cd).most_common(1)[0][0],
                        len(cd), sum(len(by_doc.get(d["doc_id"], [])) for d in cd)))
    overall = diversity(corpus, by_doc)
    by_author = {a: diversity([d for d in corpus if d["author"] == a], by_doc) for a in AUTHORS}
    author_frames = {a: {f for d in corpus if d["author"] == a for f in sentences(d["text"], by_doc.get(d["doc_id"], []))}
                     for a in AUTHORS}
    shared_frames = len(set.intersection(*author_frames.values())) if author_frames else 0
    return {"req": req, "rows": rows, "clusters": cl_rows, "overall": overall, "by_author": by_author,
            "shared_frames": shared_frames,
            "n_docs": len(corpus), "n_labels": len(labels)}


TYPE_ROWS = [("protect", "PERSON"), ("protect", "ORG"), ("protect", "ADDRESS"), ("preserve", "PB"),
             ("preserve", "CODE"), ("preserve", "EXISTING_TOKEN"), ("dont_care", "PERSON"),
             ("dont_care", "ORG_PUBLIC_CONTEXT")]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def render_stats(st, directory: Path) -> str:
    r = st["rows"]
    out = ["<!-- stats:begin (python3 check.py --write-readme 가 생성) -->", "",
           f"문서 {st['n_docs']}건, 구간 {st['n_labels']}개.", "",
           "### 군집과 분할", "", "| 군집 | 분할 | 작성자 | 문서 유형 | 문서 | 구간 |",
           "| --- | --- | --- | --- | ---: | ---: |"]
    for c, sp, a, g, n, nl in st["clusters"]:
        out.append(f"| {c} | {sp} | {a} | {GENRE_KO[g]} | {n} | {nl} |")
    out += ["", "### 유형별 분모", "", "| 역할 | 유형 | tune | check | 합계 |", "| --- | --- | ---: | ---: | ---: |"]
    for role, typ in TYPE_ROWS:
        a, b = r["tune"]["types"][(role, typ)], r["check"]["types"][(role, typ)]
        out.append(f"| {role} | {typ} | {a} | {b} | {a + b} |")
    out += ["", "### 중점 분포", "", "| 항목 | tune | check |", "| --- | ---: | ---: |"]
    for f, ko in FOCUS_KO.items():
        out.append(f"| {ko} | {r['tune']['focus'][f]} | {r['check']['focus'][f]} |")
    out.append(f"| 드문 성·복성·외자 PERSON 비율(%) | {r['tune']['rare_share']:.1f} | {r['check']['rare_share']:.1f} |")
    for a in AUTHORS:
        out.append(f"| 작성자 {a} 문서 | {r['tune']['authors'][a]} | {r['check']['authors'][a]} |")
        out.append(f"| 작성자 {a} PERSON 보호 | {r['tune']['author_person'][a]} | {r['check']['author_person'][a]} |")
    for key, ko in (("docs", "문서"), ("mixed_docs", "한·영 혼용 문서"), ("crlf_docs", "CRLF 문서"),
                    ("neg_docs", "보호 구간 없는 문서")):
        out.append(f"| {ko} | {r['tune'][key]} | {r['check'][key]} |")
    for b in BINS:
        out.append(f"| 길이 {b} 문서 | {r['tune']['bins'][b]} | {r['check']['bins'][b]} |")
    out += ["", "### 문장 틀 다양성", "",
            "구간을 `<유형>`으로 가리고 숫자를 0으로 바꾼 뒤 문장(마침표·줄바꿈 단위, 6자 이상)을 센다.", "",
            "| 지표 | tune | check | 전체 |", "| --- | ---: | ---: | ---: |"]
    o = st["overall"]
    for key, ko, fmt in (("sentences", "문장", "{}"), ("unique_frames", "고유 문장 틀", "{}"),
                         ("frame_ratio", "고유 문장 틀 비율", "{:.3f}"), ("max_frame_repeat", "최다 반복 틀 횟수", "{}"),
                         ("trigram_ratio", "고유 어절 3-gram 비율", "{:.3f}"),
                         ("person_contexts", "PERSON 앞뒤 4자 문맥", "{}"),
                         ("person_context_ratio", "고유 PERSON 문맥 비율", "{:.3f}")):
        out.append(f"| {ko} | {fmt.format(r['tune']['diversity'][key])} | "
                   f"{fmt.format(r['check']['diversity'][key])} | {fmt.format(o[key])} |")
    out += ["", "작성자별(분할 합산):", "", "| 지표 | " + " | ".join(f"작성자 {a}" for a in AUTHORS) + " |",
            "| --- |" + " ---: |" * len(AUTHORS)]
    for key, ko, fmt in (("sentences", "문장", "{}"), ("frame_ratio", "고유 문장 틀 비율", "{:.3f}"),
                         ("trigram_ratio", "고유 어절 3-gram 비율", "{:.3f}"),
                         ("person_context_ratio", "고유 PERSON 문맥 비율", "{:.3f}")):
        out.append(f"| {ko} | " + " | ".join(fmt.format(st["by_author"][a][key]) for a in AUTHORS) + " |")
    out.append(f"| 두 작성자가 함께 쓴 문장 틀 | {st['shared_frames']} | |")
    out += ["", "### 최소 요건", "", "| 구분 | 항목 | 기준 | 실제 | 충족 |", "| --- | --- | --- | ---: | --- |"]
    for sec, name, crit, actual, ok in st["req"]:
        out.append(f"| {sec} | {name} | {crit} | {actual} | {'예' if ok else '아니오'} |")
    out += ["", "### SHA-256", "", "| 파일 | SHA-256 |", "| --- | --- |"]
    for n in ("corpus.jsonl", "labels.jsonl", "source.txt", "source_b.txt", "build.py"):
        p = directory / n
        if p.exists():
            out.append(f"| `{n}` | `{sha256(p)}` |")
    out += ["", "<!-- stats:end -->"]
    return "\n".join(out)


def splice_readme(readme: str, block: str) -> str:
    pat = re.compile(r"<!-- stats:begin.*?<!-- stats:end -->", re.S)
    if not pat.search(readme):
        raise ValueError("README.ko.md has no stats block markers")
    return pat.sub(lambda _: block, readme)


# ---------------------------------------------------------------- overlap


def _plain_sentences(text: str):
    return {re.sub(r"\s+", " ", x).strip() for x in SENT_SPLIT_RE.split(text) if len(x.strip()) >= 10}


def overlap(corpus, paths: list[Path]) -> dict[str, int]:
    ours = set()
    for d in corpus:
        ours |= _plain_sentences(d["text"])
    result = {}
    for p in paths:
        theirs = set()
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
                text = row.get("text", "") if isinstance(row, dict) else ""
            except json.JSONDecodeError:
                text = line
            theirs |= _plain_sentences(text)
        result[p.as_posix()] = len(ours & theirs)
    return result


# ---------------------------------------------------------------- main


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", type=Path, default=HERE)
    ap.add_argument("--write-readme", action="store_true")
    ap.add_argument("--against", type=Path, nargs="*", default=[])
    args = ap.parse_args(argv)
    corpus, labels, raw = load(args.dir)
    errors = validate(corpus, labels, raw) + check_paths(args.dir)
    build = args.dir / "build.py"
    if build.exists() and (args.dir / "source.txt").exists():
        sys.path.insert(0, str(args.dir))
        import build as builder  # noqa: E402
        c2, l2 = builder.render(builder.load_sources(args.dir))
        if c2 != (args.dir / "corpus.jsonl").read_text(encoding="utf-8") or \
                l2 != (args.dir / "labels.jsonl").read_text(encoding="utf-8"):
            errors.append("corpus.jsonl/labels.jsonl differ from build.py output; rerun build.py")
    for e in errors:
        print("ERROR", e)
    st = compute(corpus, labels)
    unmet = [x for x in st["req"] if not x[4]]
    for sec, name, crit, actual, _ in unmet:
        print(f"UNMET {sec} / {name}: {actual} (need {crit})")
    block = render_stats(st, args.dir)
    readme = args.dir / "README.ko.md"
    if args.write_readme:
        readme.write_text(splice_readme(readme.read_text(encoding="utf-8"), block), encoding="utf-8")
    elif readme.exists() and "<!-- stats:begin" in readme.read_text(encoding="utf-8"):
        if splice_readme(readme.read_text(encoding="utf-8"), block) != readme.read_text(encoding="utf-8"):
            errors.append("README.ko.md stats block is stale; run check.py --write-readme")
            print("ERROR README.ko.md stats block is stale; run check.py --write-readme")
    for name, n in overlap(corpus, args.against).items():
        print(f"OVERLAP {name}: {n} exact sentences")
    print(f"docs={st['n_docs']} labels={st['n_labels']} errors={len(errors)} unmet={len(unmet)}")
    return 1 if errors or unmet else 0


if __name__ == "__main__":
    sys.exit(main())
