#!/usr/bin/env python3
"""Self-check for the blind holdout v2 set and generator for STATS.md.

Usage:
    python3 check_set.py                 # validate and check denominators
    python3 check_set.py --write-stats   # also rewrite STATS.md

Exit status is non-zero when a validation error is found or a required
denominator is not met.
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
GENRES = ("official", "minutes", "contract", "complaint")
GENRE_KO = {"official": "공문", "minutes": "회의록", "contract": "계약", "complaint": "민원"}
LANGS = ("ko", "mixed")
BINS = {"S": (100, 299), "M": (300, 799), "L": (800, 2000)}
NEWLINES = ("LF", "CRLF")
PROTECT_TYPES = ("PERSON", "ORG", "ADDRESS")
PRESERVE_TYPES = ("PUBLIC_BODY", "TITLE", "COMMON_NOUN", "CODE", "PUBLIC_PLACE", "ADDRESS_LIKE_ID",
                  "ORG_PUBLIC_CONTEXT", "CONTEXT", "EXISTING_TOKEN")
COMPONENT_TAGS = ("leading_admin", "internal_boundary", "number", "trailing_detail")
ADJ_TAGS = ("adj_time", "adj_verb_ending", "adj_common_word", "adj_person", "adj_org",
            "adj_public_place", "adj_address_code", "adj_existing_token")
NOJOIN_TAGS = ("no_join_blank_line", "no_join_paragraph", "no_join_table")
REASONS = set(ADJ_TAGS) | set(NOJOIN_TAGS) | {
    "addr_road", "addr_jibun", "addr_sido_full", "addr_sido_abbrev", "addr_sido_omitted",
    "addr_no_admin", "english_notation", "adj_non_bmp", "adj_address", "adj_public_body",
    "preceding_preserve", "following_preserve", "adjacent_entity", "cross_line", "break_at_space",
    "break_mid_word", "line_end_before_break", "contrast_protected", "contrast_public",
    "surname_initial_noun", "role_noun", "generic_org_noun", "region_only", "landmark",
    "facility_location", "item_code", "doc_code", "case_code", "time_expr", "verb_ending",
    "label_word"}
DOC_KEYS = {"doc_id": str, "genre": str, "lang": str, "length_bin": str, "char_len": int,
            "newline": str, "text": str}
LABEL_KEYS = {"doc_id": str, "span_id": str, "type": str, "role": str, "confuses_with": (str, type(None)),
              "reasons": list, "pair_id": (str, type(None)), "line": str, "newline": str,
              "start": int, "end": int, "text": str, "components": list}
DOC_ID_RE = re.compile(r"^BH2-(OFF|MIN|CON|CMP)-(S|M|L)-\d{2}$")
PAIR_RE = re.compile(r"^(CP|XL)-\d{2}$")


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


def validate(corpus, labels, raw_corpus_lines=None):
    errors: list[str] = []
    docs = {}
    texts = {}
    for d in corpus:
        did = d.get("doc_id", "?")
        for k, t in DOC_KEYS.items():
            if k not in d or not _type_ok(d[k], t):
                errors.append(f"{did}: corpus field {k!r} missing or wrong type")
        if set(d) - set(DOC_KEYS):
            errors.append(f"{did}: unexpected corpus fields {sorted(set(d) - set(DOC_KEYS))}")
        if any(e.startswith(f"{did}: corpus field") for e in errors):
            continue
        if not DOC_ID_RE.match(did):
            errors.append(f"{did}: bad doc_id format")
        if did in docs:
            errors.append(f"{did}: duplicate doc_id")
        docs[did] = d
        if d["genre"] not in GENRES:
            errors.append(f"{did}: bad genre {d['genre']!r}")
        if d["lang"] not in LANGS:
            errors.append(f"{did}: bad lang {d['lang']!r}")
        if d["length_bin"] not in BINS:
            errors.append(f"{did}: bad length_bin {d['length_bin']!r}")
        else:
            lo, hi = BINS[d["length_bin"]]
            if not lo <= len(d["text"]) <= hi:
                errors.append(f"{did}: length {len(d['text'])} outside bin {d['length_bin']}")
        if d["char_len"] != len(d["text"]):
            errors.append(f"{did}: char_len {d['char_len']} != len(text) {len(d['text'])}")
        text = d["text"]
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
        if text in texts:
            errors.append(f"{did}: duplicate text of {texts[text]}")
        texts[text] = did
    if raw_corpus_lines is not None:
        for line in raw_corpus_lines:
            if "\r" in line:
                errors.append("corpus.jsonl contains an unescaped CR")
                break
        for line, d in zip(raw_corpus_lines, corpus):
            if d.get("newline") == "CRLF" and "\\r\\n" not in line:
                errors.append(f"{d.get('doc_id')}: CRLF not preserved as escaped \\r\\n in corpus.jsonl")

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
        if s["role"] == "protect":
            if s["type"] not in PROTECT_TYPES:
                errors.append(f"{sid}: bad protect type {s['type']}")
            if s["confuses_with"] is not None:
                errors.append(f"{sid}: protect span must have confuses_with null")
        elif s["role"] == "preserve":
            if s["type"] not in PRESERVE_TYPES:
                errors.append(f"{sid}: bad preserve type {s['type']}")
            if s["confuses_with"] not in PROTECT_TYPES:
                errors.append(f"{sid}: preserve span needs confuses_with in {PROTECT_TYPES}")
        else:
            errors.append(f"{sid}: bad role {s['role']!r}")
        unknown = set(s["reasons"]) - REASONS
        if unknown:
            errors.append(f"{sid}: unknown reasons {sorted(unknown)}")
        if len(set(s["reasons"])) != len(s["reasons"]):
            errors.append(f"{sid}: duplicate reasons")
        if s["line"] != ("cross_line" if "\n" in seg else "inline"):
            errors.append(f"{sid}: line tag {s['line']} disagrees with text")
        if ("cross_line" in s["reasons"]) != (s["line"] == "cross_line"):
            errors.append(f"{sid}: cross_line reason disagrees with line tag")
        if s["newline"] != d["newline"]:
            errors.append(f"{sid}: newline tag {s['newline']} != document {d['newline']}")
        if s["pair_id"] is not None and not PAIR_RE.match(s["pair_id"]):
            errors.append(f"{sid}: bad pair_id {s['pair_id']}")
        if s["components"] and s["type"] != "ADDRESS":
            errors.append(f"{sid}: components only allowed on ADDRESS")
        for c in s["components"]:
            if c.get("tag") not in COMPONENT_TAGS:
                errors.append(f"{sid}: bad component tag {c.get('tag')}")
                continue
            if not (st <= c["start"] < c["end"] <= en):
                errors.append(f"{sid}: component {c['tag']} outside span")
                continue
            if text[c["start"]:c["end"]] != c.get("text"):
                errors.append(f"{sid}: component {c['tag']} text mismatch")
        per_doc[s["doc_id"]].append(s)

    for did, spans in per_doc.items():
        keys = Counter((s["start"], s["end"]) for s in spans)
        for k, n in keys.items():
            if n > 1:
                errors.append(f"{did}: {n} labels share range {k}")
        spans = sorted(spans, key=lambda s: (s["start"], s["end"]))
        for a, b in zip(spans, spans[1:]):
            if b["start"] < a["end"]:
                errors.append(f"{did}: overlapping spans {a['span_id']} and {b['span_id']}")

    pairs = defaultdict(list)
    for s in labels:
        if isinstance(s.get("pair_id"), str):
            pairs[s["pair_id"]].append(s)
    for pid, members in pairs.items():
        if pid.startswith("CP"):
            pro = [m for m in members if m["role"] == "protect" and "contrast_protected" in m["reasons"]]
            pub = [m for m in members if m["role"] == "preserve" and "contrast_public" in m["reasons"]]
            if len(pro) != 1 or len(pub) != 1 or len(members) != 2:
                errors.append(f"{pid}: contrast pair needs one protected and one public span")
            elif pro[0]["text"] != pub[0]["text"] or pro[0]["doc_id"] == pub[0]["doc_id"]:
                errors.append(f"{pid}: contrast pair texts differ or share a document")
        else:
            by_type = defaultdict(list)
            for m in members:
                by_type[m["type"]].append(m)
            for typ, ms in by_type.items():
                styles = sorted(m["newline"] for m in ms)
                norm = {m["text"].replace("\r\n", "\n") for m in ms}
                if styles != ["CRLF", "LF"] or len(norm) != 1:
                    errors.append(f"{pid}/{typ}: cross-line pair needs the same text in one LF and one CRLF doc")
    return errors


# ---------------------------------------------------------------- stats


def compute(corpus, labels):
    docs = {d["doc_id"]: d for d in corpus}
    for s in labels:
        s["_genre"] = docs[s["doc_id"]]["genre"]
        s["_lang"] = docs[s["doc_id"]]["lang"]
    prot = [s for s in labels if s["role"] == "protect"]
    pres = [s for s in labels if s["role"] == "preserve"]
    addr = [s for s in prot if s["type"] == "ADDRESS"]
    pos_docs = {s["doc_id"] for s in prot}
    st = {"docs": corpus, "labels": labels, "prot": prot, "pres": pres, "addr": addr}

    req = []

    def need(section, name, minimum, actual, exact=False):
        ok = actual == minimum if exact else actual >= minimum
        req.append((section, name, ("=" if exact else "≥") + str(minimum), actual, ok))

    need("문서", "총 문서", 120, len(corpus), exact=True)
    for g in GENRES:
        gd = [d for d in corpus if d["genre"] == g]
        need("문서", f"{GENRE_KO[g]} 문서", 30, len(gd), exact=True)
        for b in BINS:
            need("문서", f"{GENRE_KO[g]} {b} 길이 문서", 10, sum(d["length_bin"] == b for d in gd), exact=True)
        need("문서", f"{GENRE_KO[g]} 한국어 중심", 24, sum(d["lang"] == "ko" for d in gd), exact=True)
        need("문서", f"{GENRE_KO[g]} 한·영 혼용", 6, sum(d["lang"] == "mixed" for d in gd), exact=True)
        need("문서", f"{GENRE_KO[g]} 자유문 양성 없는 문서", 5,
             sum(d["doc_id"] not in pos_docs for d in gd))

    for t in PROTECT_TYPES:
        need("유형", f"{t} 양성", 100, sum(s["type"] == t for s in prot))
        need("유형", f"{t} 혼동 음성", 100, sum(s["confuses_with"] == t for s in pres))
        for g in GENRES:
            need("유형", f"{GENRE_KO[g]} {t} 양성", 20, sum(s["type"] == t and s["_genre"] == g for s in prot))
            need("유형", f"{GENRE_KO[g]} {t} 혼동 음성", 20,
                 sum(s["confuses_with"] == t and s["_genre"] == g for s in pres))
    need("유형", "문장 내 인접 보호 구간(adjacent_entity)", 20,
         sum("adjacent_entity" in s["reasons"] for s in prot))

    for t, m in (("PUBLIC_BODY", 50), ("TITLE", 50), ("COMMON_NOUN", 50), ("CODE", 50),
                 ("PUBLIC_PLACE", 20), ("ADDRESS_LIKE_ID", 20)):
        need("공개 음성", t, m, sum(s["type"] == t for s in pres))
    cp = {s["pair_id"] for s in labels if s["pair_id"] and s["pair_id"].startswith("CP")}
    need("공개 음성", "공개·보호 대조쌍", 20, len(cp))

    for tag, m in (("addr_sido_abbrev", 20), ("addr_sido_omitted", 20), ("addr_jibun", 30),
                   ("addr_road", 30)):
        need("주소 표기", tag, m, sum(tag in s["reasons"] for s in addr))
    for tag in ADJ_TAGS:
        need("주소 표기", f"주소 {tag}", 10, sum(tag in s["reasons"] for s in addr))
    need("주소 표기", "보호 주소 앞 보존 선행 구간(preceding_preserve)", 10,
         _preceding_before_address(labels))
    for tag in COMPONENT_TAGS:
        need("주소 오류 태그", f"{tag} 태깅 주소", 20,
             sum(any(c["tag"] == tag for c in s["components"]) for s in addr))

    for nl in NEWLINES:
        xl = [s for s in prot if s["line"] == "cross_line" and s["newline"] == nl]
        need("줄바꿈", f"{nl} 줄 넘김 양성", 20, len(xl))
        need("줄바꿈", f"{nl} 줄 넘김 ADDRESS", 10, sum(s["type"] == "ADDRESS" for s in xl))
        need("줄바꿈", f"{nl} 줄 넘김 ORG", 10, sum(s["type"] == "ORG" for s in xl))
    nj = [s for s in pres if any(r in s["reasons"] for r in NOJOIN_TAGS)]
    need("줄바꿈", "연결 금지 대조군", 20, len(nj))
    need("줄바꿈", "비 BMP 문자 인접 양성", 10, sum("adj_non_bmp" in s["reasons"] for s in prot))
    need("줄바꿈", "기존 토큰 인접 양성", 10, sum("adj_existing_token" in s["reasons"] for s in prot))
    st["req"] = req
    st["nojoin"] = nj
    return st


def _preceding_before_address(labels):
    by_doc = defaultdict(list)
    for s in labels:
        by_doc[s["doc_id"]].append(s)
    n = 0
    for spans in by_doc.values():
        starts = {s["start"]: s for s in spans if s["type"] == "ADDRESS" and s["role"] == "protect"}
        for s in spans:
            if s["role"] == "preserve" and "preceding_preserve" in s["reasons"] and s["end"] in starts:
                n += 1
    return n


def _table(header, rows):
    out = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    for r in rows:
        out.append("| " + " | ".join(str(c) for c in r) + " |")
    return "\n".join(out)


def sha256(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def render_stats(st, directory: Path):
    corpus, labels, prot, pres, addr = st["docs"], st["labels"], st["prot"], st["pres"], st["addr"]
    pos_docs = {s["doc_id"] for s in prot}
    L = ["# 블라인드 홀드아웃 v2 — 실제 분모", "",
         "`python3 check_set.py --write-stats` 가 `corpus.jsonl`·`labels.jsonl` 에서 생성한다. 손으로 고치지 않는다.",
         "분모 단위는 문서별 고유 `(start, end)` 이고, 사유별 집계는 구간당 사유마다 1회, 합계는 구간당 1회다.", "",
         "## 파일", "",
         _table(["파일", "SHA-256"], [(f"`{n}`", f"`{sha256(directory / n)}`")
                                      for n in ("corpus.jsonl", "labels.jsonl")]), "",
         f"문서 {len(corpus)}개, 구간 {len(labels)}개(보호 {len(prot)}, 보존 {len(pres)}), "
         f"총 {sum(len(d['text']) for d in corpus)}자.", "",
         "## 요구 분모 대비 실제", "",
         _table(["구분", "항목", "요구", "실제", "판정"],
                [(a, b, c, d, "충족" if ok else "**미달**") for a, b, c, d, ok in st["req"]]), "",
         "## 문서", ""]
    rows = []
    for g in GENRES:
        for lang in LANGS:
            cells = [sum(d["genre"] == g and d["lang"] == lang and d["length_bin"] == b for d in corpus)
                     for b in BINS]
            nl = sum(d["genre"] == g and d["lang"] == lang and d["newline"] == "CRLF" for d in corpus)
            zero = sum(d["genre"] == g and d["lang"] == lang and d["doc_id"] not in pos_docs for d in corpus)
            rows.append((GENRE_KO[g], lang, *cells, sum(cells), nl, zero))
    L += [_table(["문체", "언어", "S", "M", "L", "계", "CRLF", "양성 없음"], rows), ""]
    lens = defaultdict(list)
    for d in corpus:
        lens[d["length_bin"]].append(len(d["text"]))
    L += [_table(["길이 구간", "범위", "문서", "최소", "최대"],
                 [(b, f"{lo}–{hi}", len(lens[b]), min(lens[b]), max(lens[b])) for b, (lo, hi) in BINS.items()]),
          ""]

    L += ["## 보호 구간(양성)", ""]
    rows = []
    for t in PROTECT_TYPES:
        row = [t]
        for g in GENRES:
            row.append(sum(s["type"] == t and s["_genre"] == g for s in prot))
        row += [sum(s["type"] == t and s["_lang"] == "ko" for s in prot),
                sum(s["type"] == t and s["_lang"] == "mixed" for s in prot),
                sum(s["type"] == t and "english_notation" in s["reasons"] for s in prot),
                sum(s["type"] == t for s in prot)]
        rows.append(row)
    L += [_table(["유형", *[GENRE_KO[g] for g in GENRES], "한국어 중심 문서", "혼용 문서", "영문 표기", "계"], rows), ""]

    L += ["## 혼동 음성(보존, `confuses_with` 기준)", ""]
    rows = []
    for t in PROTECT_TYPES:
        row = [t]
        for g in GENRES:
            row.append(sum(s["confuses_with"] == t and s["_genre"] == g for s in pres))
        row += [sum(s["confuses_with"] == t and s["_lang"] == "ko" for s in pres),
                sum(s["confuses_with"] == t and s["_lang"] == "mixed" for s in pres),
                sum(s["confuses_with"] == t for s in pres)]
        rows.append(row)
    L += [_table(["혼동 대상", *[GENRE_KO[g] for g in GENRES], "한국어 중심 문서", "혼용 문서", "계"], rows), ""]

    L += ["## 보존 구간 유형", ""]
    rows = []
    for t in PRESERVE_TYPES:
        rows.append((t, *[sum(s["type"] == t and s["_genre"] == g for s in pres) for g in GENRES],
                     sum(s["type"] == t and s["_lang"] == "ko" for s in pres),
                     sum(s["type"] == t and s["_lang"] == "mixed" for s in pres),
                     sum(s["type"] == t for s in pres)))
    L += [_table(["유형", *[GENRE_KO[g] for g in GENRES], "한국어 중심 문서", "혼용 문서", "계"], rows), ""]

    L += ["## 주소 표기·인접·성분", ""]
    tags = ["addr_road", "addr_jibun", "addr_sido_full", "addr_sido_abbrev", "addr_sido_omitted",
            "addr_no_admin", "english_notation", *ADJ_TAGS, "adj_non_bmp", "adjacent_entity",
            "cross_line", "line_end_before_break"]
    rows = [(t, *[sum(t in s["reasons"] and s["_genre"] == g for s in addr) for g in GENRES],
             sum(t in s["reasons"] for s in addr)) for t in tags]
    L += [_table(["ADDRESS 사유", *[GENRE_KO[g] for g in GENRES], "계"], rows), ""]
    rows = []
    for tag in COMPONENT_TAGS:
        rows.append((tag, sum(any(c["tag"] == tag for c in s["components"]) for s in addr),
                     sum(c["tag"] == tag for s in addr for c in s["components"])))
    L += [_table(["주소 성분", "태깅 주소", "성분 범위 수"], rows), ""]
    L += [f"보호 주소 바로 앞 보존 선행 구간(`preceding_preserve`): {_preceding_before_address(labels)}개.", ""]

    L += ["## 인접 맥락(전체 보호 구간)", ""]
    tags = [*ADJ_TAGS, "adj_address", "adj_public_body", "adj_non_bmp", "adjacent_entity"]
    rows = [(t, *[sum(t in s["reasons"] and s["type"] == ty for s in prot) for ty in PROTECT_TYPES],
             sum(t in s["reasons"] for s in prot)) for t in tags]
    L += [_table(["사유", *PROTECT_TYPES, "계"], rows), ""]

    L += ["## 줄바꿈·좌표", ""]
    rows = []
    for nl in NEWLINES:
        for line in ("inline", "cross_line"):
            rows.append((nl, line, *[sum(s["newline"] == nl and s["line"] == line and s["type"] == t
                                         for s in prot) for t in PROTECT_TYPES],
                         sum(s["newline"] == nl and s["line"] == line for s in pres)))
    L += [_table(["줄바꿈", "구간 위치", *[f"{t} 양성" for t in PROTECT_TYPES], "보존"], rows), ""]
    rows = [(t, *[sum(t in s["reasons"] and s["newline"] == nl for s in st["nojoin"]) for nl in NEWLINES],
             sum(t in s["reasons"] for s in st["nojoin"])) for t in NOJOIN_TAGS]
    L += [_table(["연결 금지 대조군", "LF", "CRLF", "계"], rows), ""]
    brk = Counter(r for s in prot if s["line"] == "cross_line" for r in s["reasons"]
                  if r in ("break_at_space", "break_mid_word"))
    xlp = {s["pair_id"] for s in prot if s["pair_id"] and s["pair_id"].startswith("XL")}
    L += [f"줄 넘김 양성 넘김 위치: 성분 경계 공백 {brk['break_at_space']}개, 어절 중간 {brk['break_mid_word']}개. "
          f"LF·CRLF 같은 문자열 짝 {len(xlp)}쌍(주소·기관 각 1개씩).", ""]

    L += ["## 사유 태그 전체", ""]
    rc = Counter(r for s in labels for r in s["reasons"])
    L += [_table(["사유", "보호", "보존", "계"],
                 [(r, sum(r in s["reasons"] for s in prot), sum(r in s["reasons"] for s in pres), n)
                  for r, n in sorted(rc.items())]), ""]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=Path, default=HERE)
    ap.add_argument("--write-stats", action="store_true")
    args = ap.parse_args(argv)
    corpus, labels, raw = load(args.dir)
    errors = validate(corpus, labels, raw)
    for e in errors:
        print("ERROR", e)
    st = compute(corpus, labels)
    unmet = [r for r in st["req"] if not r[4]]
    for sec, name, minimum, actual, _ in unmet:
        print(f"UNMET {sec} / {name}: required {minimum}, actual {actual}")
    if args.write_stats:
        (args.dir / "STATS.md").write_text(render_stats(st, args.dir).rstrip("\n") + "\n", encoding="utf-8")
    print(f"{len(corpus)} documents, {len(labels)} spans, {len(errors)} errors, {len(unmet)} unmet requirements")
    return 1 if errors or unmet else 0


if __name__ == "__main__":
    sys.exit(main())
