#!/usr/bin/env python3
"""Self-check and statistics for the public dev7 Korean prose FP development set.

Usage (run from this directory):
    python3 check.py                 # validate schema, split, label consistency, minimums
    python3 check.py --write-stats   # also rewrite STATS.md

Exit status is non-zero when a validation error is found or a required
minimum is not met. Schema helpers come from the blind v2 check_set.py and
the v3-dev calibration check.py so the three sets stay loader-compatible.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
KO_PROSE = HERE.parent


def _module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V2 = _module("dev7_bh2_check_set", KO_PROSE / "blind_holdout_v2" / "check_set.py")
V3 = _module("dev7_v3dev_check", KO_PROSE / "calibration_v3dev" / "expanded" / "check.py")

SPLITS = ("tune", "check")
AUTHOR = "D7"
GENRES = ("official", "minutes", "contract", "complaint", "messenger", "press", "counsel")
GENRE_CODE = {"official": "OFF", "minutes": "MIN", "contract": "CON", "complaint": "CMP",
              "messenger": "MSG", "press": "PRS", "counsel": "CNS"}
GENRE_KO = {"official": "공문", "minutes": "회의록", "contract": "계약", "complaint": "민원",
            "messenger": "메신저", "press": "보도자료", "counsel": "상담 기록"}
LANGS = ("ko", "mixed")
BINS = V3.BINS
NEWLINES = ("LF", "CRLF")
PROTECT_TYPES = ("PERSON", "ORG", "ADDRESS")
PUBLIC_TYPES = ("PUBLIC_BODY", "TITLE", "CODE", "COMMON_NOUN")
PRESERVE_TYPES = (*PUBLIC_TYPES, "PUBLIC_PLACE", "ADDRESS_LIKE_ID", "EXISTING_TOKEN")
DONT_CARE_TYPES = ("PERSON", "ORG_PUBLIC_CONTEXT")
ROLES = ("protect", "preserve", "dont_care")
FIXED_CONFUSION = {"PUBLIC_BODY": "ORG", "TITLE": "PERSON", "PUBLIC_PLACE": "ADDRESS",
                   "ADDRESS_LIKE_ID": "ADDRESS"}

CODE_REASONS = {"doc_code", "case_code", "law_ref", "admin_code", "item_code"}
MANUAL_REASONS = CODE_REASONS | {"given_only", "nickname", "masked", "surname_only", "public_context",
                                 "context_dependent", "lexicon"}
ADJ_REASON = {"PUBLIC_BODY": "adj_public_body", "TITLE": "adj_title", "CODE": "adj_code",
              "COMMON_NOUN": "adj_common_noun", "PUBLIC_PLACE": "adj_public_place",
              "ADDRESS_LIKE_ID": "adj_address_like", "EXISTING_TOKEN": "adj_existing_token"}
AUTO_REASONS = {*ADJ_REASON.values(), "adj_protected", "adjacent_entity", "particle_attached",
                "compound_surname", "rare_surname", "single_given", "table_cell", "list_item",
                "cross_line", "english_notation"}
REASONS = MANUAL_REASONS | AUTO_REASONS
CONTRAST_REASONS = ("adj_public_body", "adj_title", "adj_code", "adj_common_noun")

DOC_ID_RE = re.compile(r"^D7-([A-Z]{3}\d)-(\d{2})$")
DOC_KEYS = V3.DOC_KEYS
LABEL_KEYS = V3.LABEL_KEYS
TOKEN_RE = V3.TOKEN_RE

# ---------------------------------------------------------------- lexicon (LABEL_GUIDE §4.3)

_TITLES = """
과장 과장님 대리 대리님 부장 부장님 차장 차장님 팀장 팀장님 주무관 주무관님 사무관 사무관님 실장 실장님
본부장 본부장님 대표 대표님 대표자 대표이사 원장 원장님 교수 교수님 선생님 담당자 담당자님 주임 주임님
센터장 센터장님 소장 소장님 국장 국장님 계장 계장님 위원장 위원장님 위원 위원님 간사 상담사 상담사님 상담원
민원인 신청인 임대인 임차인 매도인 매수인 보호자 기자 변호사 변호사님 세무사 노무사 간호사 매니저 매니저님
고객님 의뢰인 피해자 신고인 작성자 수령인 대리인 관리인 대변인 장관 차관 청장 구청장 군수 사장 사장님
회장 회장님 조교 강사 내담자 상담자 반장 반장님 동대표 관리소장 입주민 세입자 집주인 사원 인턴 파트장
파트장님 이장 이장님 장학사 교사 이사장 연구원 책임연구원 감독관 전담사 수급인 현장대리인 현장소장
인사담당자 CTO 심사역 부위원장 간호부장 행정실장 면장 학부모위원 교원위원 지역위원 분과위원 주민자치위원
부회장 총무 경리 영양교사 단장 근로자 사업주 위탁자 수탁자 발주자 근로감독관 학부모 점장 기사님 서기관 산업안전감독관 선장 박사 경감 순경 수사관 지사장 전문상담교사 상담교사 청소년상담사 정신건강전문요원 공익법무관 사회복지주무관
방문간호사 교육복지사 대상자 책임교사 관리부장 딜러 사회복지사 엄마 아빠 고모 이모 언니 오빠 누나 아들 어머니 아버지 남편 아내 할머니 할아버지 시어머니 담임 담임선생님 원무과장
PM CEO Manager Director
"""
_NOUN_PERSON = """
이번 이번주 이번달 정기 조정안 신제품 전세 공지 임대 주민 배송 서명 안내 최종 최근 한도 장기 오전 오후 송금
하자 연체 노후 지연 주말 신규 임시 홍보 정산 조치 유선 신고 반려 마감 금일 소액 정상 전입 장애 민원 안건
성명 우선 강화 문의 변경 방문 문자 하반기 상반기 공문 서류 원본 사본
"""
_NOUN_ORG = """
협력업체 협력사 고객사 시공사 관리사무소 거래처 본사 고객센터 콜센터 운영사 하청업체 대부업체 납품업체 위탁업체 수탁사 입주사
대리점 가맹점 본점 택배사 보험사 은행 시행사 원청 공급사 제조사 판매처 학원 병원 약국 어린이집 부동산
"""
_NOUN_ADDRESS = """
정문 후문 주차장 지하주차장 로비 현장 맞은편 인근 옥상 놀이터
"""
LEXICON: dict[str, tuple[str, str]] = {}
for _words, _entry in ((_TITLES, ("TITLE", "PERSON")), (_NOUN_PERSON, ("COMMON_NOUN", "PERSON")),
                       (_NOUN_ORG, ("COMMON_NOUN", "ORG")), (_NOUN_ADDRESS, ("COMMON_NOUN", "ADDRESS"))):
    for _w in _words.split():
        LEXICON.setdefault(_w, _entry)
        if _entry[0] == "TITLE" and not _w.endswith("님") and re.match(r"[가-힣]", _w):
            LEXICON.setdefault(_w + "님", _entry)
LEXICON_ORDER = sorted(LEXICON, key=lambda w: (-len(w), w))
PARTICLES = tuple(sorted("""
은 는 이 가 을 를 의 에 와 과 도 만 로 으로 님 씨 께 께서 에게 에서 랑 이랑 한테 측 쪽 들 까지 부터 처럼
이며 이고 이나 이다 입니다 요 하고 중
""".split(), key=len, reverse=True))
_WORD_CHAR = re.compile(r"[가-힣A-Za-z0-9]")


def bounded(text: str, start: int, end: int) -> bool:
    """True when text[start:end] stands as a word: not glued to a word on the left,
    and followed by a non-Hangul character, the end, or a particle/honorific."""
    if start > 0 and _WORD_CHAR.match(text[start - 1]):
        return False
    if end >= len(text):
        return True
    nxt = text[end]
    if re.match(r"[A-Za-z0-9]", text[start:end][-1:]) and re.match(r"[A-Za-z0-9]", nxt):
        return False
    if not re.match(r"[가-힣]", nxt):
        return True
    return text.startswith(PARTICLES, end)


def lexicon_hits(text: str, taken: list[tuple[int, int]]):
    """Longest-match lexicon occurrences that do not overlap an existing span."""
    taken = sorted(taken)
    hits = []
    i = 0
    while i < len(text):
        if any(a <= i < b for a, b in taken):
            i += 1
            continue
        for w in LEXICON_ORDER:
            j = i + len(w)
            if text.startswith(w, i) and bounded(text, i, j) and not any(a < j and i < b for a, b in taken):
                hits.append((i, j, w))
                i = j
                break
        else:
            i += 1
    return hits


# ---------------------------------------------------------------- loading


def load(directory: Path):
    return V3.load(directory)


# ---------------------------------------------------------------- derived reasons


def _gap(text: str, a, b):
    """Characters between two spans when they sit on one line, else None."""
    lo, hi = (a, b) if a[0] <= b[0] else (b, a)
    between = text[lo[1]:hi[0]]
    if lo[1] > hi[0] or "\n" in between or "\r" in between:
        return None
    return between


def derive_reasons(text: str, span: dict, doc_spans: list[dict]) -> set[str]:
    st, en = span["start"], span["end"]
    seg = text[st:en]
    out: set[str] = set()
    if "\n" in seg:
        out.add("cross_line")
    ls, le = V3._line_bounds(text, st)
    line = text[ls:le].rstrip("\r")
    if "|" in line or "\t" in line or re.search(r"\S {2,}\S", line):
        out.add("table_cell")
    if V3.LIST_MARK_RE.match(line):
        out.add("list_item")
    if re.search(r"[A-Za-z]", seg):
        out.add("english_notation")
    typ, role = span["type"], span["role"]
    manual = set(span.get("reasons", ())) & MANUAL_REASONS
    if role == "protect" and typ in ("PERSON", "ORG") and en < len(text) and re.match(r"[가-힣]", text[en]):
        out.add("particle_attached")
    if role == "protect" and typ == "PERSON" and not manual & {"given_only", "nickname"}:
        if re.fullmatch(r"[가-힣]{2,5}", seg):
            if seg.startswith(V3.COMPOUND_SURNAMES) and len(seg) >= 3:
                out.add("compound_surname")
                if len(seg) == 3:
                    out.add("single_given")
            else:
                if seg[0] not in V3.COMMON_SURNAMES:
                    out.add("rare_surname")
                if len(seg) == 2:
                    out.add("single_given")
        elif any(r in seg.lower() for r in V3.COMPOUND_ROMAN):
            out.add("compound_surname")
    for o in doc_spans:
        if o is span or o["role"] == "dont_care":
            continue
        between = _gap(text, (st, en), (o["start"], o["end"]))
        if between is None:
            continue
        if role == "protect" and o["role"] == "preserve" and between in ("", " "):
            out.add(ADJ_REASON[o["type"]])
        elif role == "preserve" and o["role"] == "protect" and between in ("", " "):
            out.add("adj_protected")
        elif role == "protect" and o["role"] == "protect" and between in ("", " ", ",", ", "):
            out.add("adjacent_entity")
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
    cluster_genre: dict[str, set] = defaultdict(set)
    for d in corpus:
        did = d.get("doc_id", "?")
        bad = False
        for k, t in DOC_KEYS.items():
            if k not in d or not V2._type_ok(d[k], t):
                errors.append(f"{did}: corpus field {k!r} missing or wrong type")
                bad = True
        if list(d) != list(DOC_KEYS):
            errors.append(f"{did}: corpus keys not in loader order {list(DOC_KEYS)}")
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
        if d["author"] != AUTHOR:
            errors.append(f"{did}: bad author {d['author']!r}")
        if d["genre"] not in GENRES:
            errors.append(f"{did}: bad genre {d['genre']!r}")
        elif not d["cluster"].startswith(GENRE_CODE[d["genre"]]):
            errors.append(f"{did}: cluster {d['cluster']} does not match genre {d['genre']}")
        cluster_split[d["cluster"]].add(d["split"])
        cluster_genre[d["cluster"]].add(d["genre"])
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
        for name, rx in V3.UNSAFE_PATTERNS.items():
            if rx.search(text):
                errors.append(f"{did}: text contains a {name} pattern")
        if text in texts:
            errors.append(f"{did}: duplicate text of {texts[text]}")
        texts[text] = did
    for cluster in cluster_split:
        if len(cluster_split[cluster]) != 1:
            errors.append(f"cluster {cluster}: documents in more than one split")
        if len(cluster_genre[cluster]) != 1:
            errors.append(f"cluster {cluster}: documents of more than one genre")
    if raw_corpus_lines is not None and any("\r" in line for line in raw_corpus_lines):
        errors.append("corpus.jsonl contains an unescaped CR")

    span_ids = set()
    per_doc = defaultdict(list)
    for s in labels:
        sid = s.get("span_id", "?")
        bad = False
        for k, t in LABEL_KEYS.items():
            if k not in s or not V2._type_ok(s[k], t):
                errors.append(f"{sid}: label field {k!r} missing or wrong type")
                bad = True
        if list(s) != list(LABEL_KEYS):
            errors.append(f"{sid}: label keys not in loader order")
        if bad:
            continue
        if sid in span_ids:
            errors.append(f"{sid}: duplicate span_id")
        span_ids.add(sid)
        d = docs.get(s["doc_id"])
        if d is None:
            errors.append(f"{sid}: unknown doc_id {s['doc_id']}")
            continue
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
            if reasons & {"given_only", "nickname"} and typ != "PERSON":
                errors.append(f"{sid}: given_only/nickname only on PERSON")
        elif role == "preserve":
            if typ not in PRESERVE_TYPES:
                errors.append(f"{sid}: bad preserve type {typ}")
            if cw not in PROTECT_TYPES:
                errors.append(f"{sid}: preserve span needs confuses_with in {PROTECT_TYPES}")
            if typ in FIXED_CONFUSION and cw != FIXED_CONFUSION[typ]:
                errors.append(f"{sid}: {typ} must confuse with {FIXED_CONFUSION[typ]}")
            if (typ == "CODE") != bool(reasons & CODE_REASONS):
                errors.append(f"{sid}: CODE reasons only and always on CODE spans")
            if typ == "EXISTING_TOKEN":
                tm = TOKEN_RE.fullmatch(seg)
                if not tm:
                    errors.append(f"{sid}: EXISTING_TOKEN text is not a placeholder token")
                elif cw != tm.group(1):
                    errors.append(f"{sid}: EXISTING_TOKEN confuses_with {cw} != token kind {tm.group(1)}")
            if "lexicon" in reasons and LEXICON.get(seg) != (typ, cw):
                errors.append(f"{sid}: lexicon reason but {seg!r} is not a {typ}/{cw} lexicon entry")
        elif role == "dont_care":
            if typ not in DONT_CARE_TYPES:
                errors.append(f"{sid}: bad dont_care type {typ}")
            elif typ == "PERSON":
                if cw is not None or not reasons & {"surname_only", "masked"}:
                    errors.append(f"{sid}: dont_care PERSON needs confuses_with null and surname_only or masked")
            elif cw != "ORG" or "public_context" not in reasons:
                errors.append(f"{sid}: ORG_PUBLIC_CONTEXT needs confuses_with ORG and public_context")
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
        if s["pair_id"] is not None or s["components"]:
            errors.append(f"{sid}: pair_id must be null and components empty in this set")
        per_doc[s["doc_id"]].append(s)

    for did, spans in per_doc.items():
        text = docs[did]["text"]
        spans_sorted = sorted(spans, key=lambda s: (s["start"], s["end"]))
        if spans != spans_sorted:
            errors.append(f"{did}: labels are not stored in text order")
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
    errors += consistency(docs, per_doc)
    for did, d in docs.items():
        for m in TOKEN_RE.finditer(d["text"]):
            if not any(s["start"] == m.start() and s["end"] == m.end() and s["type"] == "EXISTING_TOKEN"
                       for s in per_doc.get(did, [])):
                errors.append(f"{did}: placeholder {m.group(0)} at {m.start()} is not labeled")
    return errors


def _covered(spans, start, end):
    return any(s["start"] <= start and end <= s["end"] for s in spans)


def consistency(docs: dict, per_doc: dict) -> list[str]:
    """Label consistency within a document and across the whole set."""
    errors = []
    # 1. lexicon: every bounded occurrence is labeled, and lexicon spans are exactly those occurrences.
    for did, d in docs.items():
        spans = per_doc.get(did, [])
        explicit = [(s["start"], s["end"]) for s in spans if "lexicon" not in s["reasons"]]
        hits = {(a, b) for a, b, _ in lexicon_hits(d["text"], explicit)}
        recorded = {(s["start"], s["end"]) for s in spans if "lexicon" in s["reasons"]}
        for a, b in sorted(hits - recorded):
            errors.append(f"{did}: lexicon word {d['text'][a:b]!r} at {a} is not labeled")
        for a, b in sorted(recorded - hits):
            errors.append(f"{did}: lexicon span {d['text'][a:b]!r} at {a} is not a lexicon hit")
    # 2. one string, one judgement across the set unless marked context_dependent.
    judged = defaultdict(set)
    flagged = set()
    for spans in per_doc.values():
        for s in spans:
            judged[s["text"]].add((s["role"], s["type"]))
            if "context_dependent" in s["reasons"]:
                flagged.add(s["text"])
    for text, kinds in sorted(judged.items()):
        if len(kinds) > 1 and text not in flagged:
            errors.append(f"set: {text!r} labeled as {sorted(kinds)} without context_dependent")
    # 3. repeats: protected values within the document, public names and titles across the set.
    set_wide = {s["text"] for spans in per_doc.values() for s in spans
                if s["type"] in ("PUBLIC_BODY", "TITLE", "COMMON_NOUN") and len(s["text"]) >= 2}
    for did, d in docs.items():
        text = d["text"]
        spans = per_doc.get(did, [])
        wanted = set_wide | {s["text"] for s in spans if s["role"] == "protect" and len(s["text"]) >= 2}
        for w in sorted(wanted):
            for m in re.finditer(re.escape(w), text):
                if bounded(text, m.start(), m.end()) and not _covered(spans, m.start(), m.end()):
                    errors.append(f"{did}: unlabeled repeat of {w!r} at {m.start()}")
    return errors


def check_paths(directory: Path) -> list[str]:
    return V3.check_paths(directory)


# ---------------------------------------------------------------- statistics

OVERLAP_TARGETS = ("calibration_v3dev/corpus.jsonl", "calibration_v3dev/expanded/corpus.jsonl",
                   "generalization/holdout/corpus.jsonl", "cp04/corpus.txt", "address_start/corpus.jsonl",
                   "line_breaks/corpus.jsonl", "line_breaks/corpus.v2.jsonl", "public_body_review/cases.json")
VALUE_TARGETS = ("calibration_v3dev/labels.jsonl", "calibration_v3dev/expanded/labels.jsonl")


def shared_values(labels, paths) -> dict[str, int]:
    ours = {(s["type"], s["text"]) for s in labels if s["role"] == "protect"}
    out = {}
    for p in paths:
        theirs = set()
        for line in p.read_text(encoding="utf-8").splitlines():
            if line:
                row = json.loads(line)
                if row.get("role") == "protect":
                    theirs.add((row["type"], row["text"]))
        out[p.relative_to(KO_PROSE).as_posix()] = len(ours & theirs)
    return out


def _p90(values):
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[max(0, -(-9 * len(ordered) // 10) - 1)]


def compute(corpus, labels):
    docs = {d["doc_id"]: d for d in corpus}
    by_doc = defaultdict(list)
    for s in labels:
        by_doc[s["doc_id"]].append(s)
    genre_of = {s["span_id"]: docs[s["doc_id"]]["genre"] for s in labels if s["doc_id"] in docs}
    prot = [s for s in labels if s["role"] == "protect"]
    pres = [s for s in labels if s["role"] == "preserve"]
    pos_docs = {s["doc_id"] for s in prot}
    clusters = sorted({d["cluster"] for d in corpus})
    split_of = {d["cluster"]: d["split"] for d in corpus}
    req = []

    def need(section, name, minimum, actual, exact=False):
        ok = actual == minimum if exact else actual >= minimum
        req.append((section, name, ("=" if exact else "≥") + str(minimum), actual, ok))

    need("문서", "총 문서", 150, len(corpus))
    need("문서", "문서 군집", 21, len(clusters))
    for g in GENRES:
        gd = [d for d in corpus if d["genre"] == g]
        gc = {d["cluster"] for d in gd}
        k = GENRE_KO[g]
        need("문서", f"{k} 문서", 18, len(gd))
        need("문서", f"{k} 군집", 3, len(gc))
        for sp in SPLITS:
            need("문서", f"{k} {sp} 군집", 1, sum(split_of[c] == sp for c in gc))
        for b, minimum in (("S", 4), ("M", 5), ("L", 3)):
            need("문서", f"{k} {b} 길이 문서", minimum, sum(d["length_bin"] == b for d in gd))
        need("문서", f"{k} 양성 없는 문서", 3, sum(d["doc_id"] not in pos_docs for d in gd))
        need("문서", f"{k} 한·영 혼용", 2, sum(d["lang"] == "mixed" for d in gd))
        need("문서", f"{k} CRLF", 2, sum(d["newline"] == "CRLF" for d in gd))
    value_splits = defaultdict(set)
    for s in prot:
        value_splits[(s["type"], s["text"])].add(docs[s["doc_id"]]["split"])
    need("분할", "tune·check 공유 보호 값", 0, sum(len(v) > 1 for v in value_splits.values()), exact=True)

    for t, m in (("PERSON", 250), ("ORG", 100), ("ADDRESS", 40)):
        need("유형", f"{t} 보호", m, sum(s["type"] == t for s in prot))
    for t, m in (("PUBLIC_BODY", 150), ("TITLE", 250), ("CODE", 80), ("COMMON_NOUN", 250)):
        need("공개 범주", f"{t} 보존", m, sum(s["type"] == t for s in pres))
        for g in GENRES:
            need("공개 범주", f"{GENRE_KO[g]} {t}", 5,
                 sum(s["type"] == t and genre_of[s["span_id"]] == g for s in pres))
    for r, m in (("adj_public_body", 40), ("adj_title", 80), ("adj_code", 15), ("adj_common_noun", 20)):
        need("대비 인접", f"{r} 보호 구간", m, sum(r in s["reasons"] for s in prot))
    for g in GENRES:
        need("대비 인접", f"{GENRE_KO[g]} 대비 인접 보호 구간", 5,
             sum(genre_of[s["span_id"]] == g and any(r in s["reasons"] for r in CONTRAST_REASONS) for s in prot))
    div = V3.diversity(corpus, by_doc)
    need("다양성", "고유 문장 틀 비율(%)", 90, round(100 * div["frame_ratio"]))
    overlaps = V3.overlap(corpus, [KO_PROSE / p for p in OVERLAP_TARGETS if (KO_PROSE / p).exists()])
    overlaps = {Path(k).relative_to(KO_PROSE).as_posix(): v for k, v in overlaps.items()}
    need("중복", "기존 공개 세트와 같은 문장", 0, sum(overlaps.values()), exact=True)
    values = shared_values(labels, [KO_PROSE / p for p in VALUE_TARGETS if (KO_PROSE / p).exists()])
    need("중복", "기존 공개 세트와 같은 보호 값", 0, sum(values.values()), exact=True)
    return {"docs": corpus, "labels": labels, "prot": prot, "pres": pres, "by_doc": by_doc,
            "genre_of": genre_of, "clusters": clusters, "split_of": split_of, "pos_docs": pos_docs,
            "req": req, "diversity": div, "overlaps": overlaps, "values": values}


def render_stats(st, directory: Path) -> str:
    corpus, labels, prot, pres = st["docs"], st["labels"], st["prot"], st["pres"]
    by_doc, genre_of, pos_docs = st["by_doc"], st["genre_of"], st["pos_docs"]
    T = V2._table
    L = ["# dev7 공개 개발 세트 — 실제 분모", "",
         "`python3 check.py --write-stats`가 `corpus.jsonl`·`labels.jsonl`에서 생성한다. 손으로 고치지 않는다.",
         "분모 단위는 문서별 고유 `(start, end)`다. 사유별 집계는 구간당 사유마다 1회, 합계는 구간당 1회다.", "",
         "## 파일", "",
         T(["파일", "SHA-256"], [(f"`{n}`", f"`{V2.sha256(directory / n)}`") for n in ("corpus.jsonl", "labels.jsonl")]),
         "",
         f"문서 {len(corpus)}개, 군집 {len(st['clusters'])}개, 구간 {len(labels)}개"
         f"(보호 {len(prot)}, 보존 {len(pres)}, 판정 제외 {len(labels) - len(prot) - len(pres)}), "
         f"총 {sum(len(d['text']) for d in corpus)}자.", "",
         "## 요구 분모 대비 실제", "",
         T(["구분", "항목", "요구", "실제", "판정"],
           [(a, b, c, d, "충족" if ok else "**미달**") for a, b, c, d, ok in st["req"]]), ""]

    L += ["## 문서", ""]
    rows = []
    for g in GENRES:
        gd = [d for d in corpus if d["genre"] == g]
        rows.append((GENRE_KO[g], *[sum(d["split"] == sp for d in gd) for sp in SPLITS],
                     *[sum(d["length_bin"] == b for d in gd) for b in BINS],
                     sum(d["lang"] == "mixed" for d in gd), sum(d["newline"] == "CRLF" for d in gd),
                     sum(d["doc_id"] not in pos_docs for d in gd), len({d["cluster"] for d in gd}), len(gd)))
    L += [T(["문체", "tune", "check", "S", "M", "L", "혼용", "CRLF", "양성 없음", "군집", "계"], rows), ""]
    lens = defaultdict(list)
    for d in corpus:
        lens[d["length_bin"]].append(len(d["text"]))
    L += [T(["길이 구간", "범위", "문서", "최소", "중앙값", "최대"],
            [(b, f"{lo}–{hi}", len(lens[b]), min(lens[b]), int(statistics.median(lens[b])), max(lens[b]))
             for b, (lo, hi) in BINS.items() if lens[b]]), ""]

    L += ["## 문서 군집", "",
          "군집은 한 골격(템플릿)에서 파생한 문서 묶음이고 분할 단위다. 신뢰 구간은 군집 단위 bootstrap으로 낸다.", ""]
    rows = []
    for c in st["clusters"]:
        cd = [d for d in corpus if d["cluster"] == c]
        cs = [s for d in cd for s in by_doc.get(d["doc_id"], [])]
        rows.append((c, GENRE_KO[cd[0]["genre"]], st["split_of"][c], len(cd),
                     "/".join(str(sum(d["length_bin"] == b for d in cd)) for b in BINS),
                     sum(d["doc_id"] not in pos_docs for d in cd),
                     sum(s["role"] == "protect" for s in cs), sum(s["role"] == "preserve" for s in cs),
                     sum(s["role"] == "dont_care" for s in cs)))
    L += [T(["군집", "문체", "분할", "문서", "S/M/L", "양성 없음", "보호", "보존", "판정 제외"], rows), ""]

    def by_genre_table(title, items, pick):
        out = []
        for name, pred in items:
            cells = [sum(pred(s) and genre_of[s["span_id"]] == g for s in pick) for g in GENRES]
            tune = sum(pred(s) and st["split_of"][s["doc_id"].split("-")[1]] == "tune" for s in pick)
            out.append((name, *cells, tune, sum(cells) - tune, sum(cells)))
        return [title, "", T(["유형", *[GENRE_KO[g] for g in GENRES], "tune", "check", "계"], out), ""]

    L += by_genre_table("## 보호 구간(양성)", [(t, lambda s, t=t: s["type"] == t) for t in PROTECT_TYPES], prot)
    L += by_genre_table("## 보존 구간(공개 음성)", [(t, lambda s, t=t: s["type"] == t) for t in PRESERVE_TYPES], pres)
    L += by_genre_table("## 혼동 음성(보존, `confuses_with` 기준)",
                        [(t, lambda s, t=t: s["confuses_with"] == t) for t in PROTECT_TYPES], pres)
    dc = [s for s in labels if s["role"] == "dont_care"]
    L += by_genre_table("## 판정 제외", [(t, lambda s, t=t: s["type"] == t) for t in DONT_CARE_TYPES], dc)
    L += by_genre_table("## 대비 인접(보호 구간에 공백 1칸 이하로 붙은 보존 구간)",
                        [(r, lambda s, r=r: r in s["reasons"]) for r in
                         (*CONTRAST_REASONS, "adj_public_place", "adj_address_like", "adj_existing_token",
                          "adjacent_entity")], prot)

    L += ["## 문서당 보존 구간", "",
          "후보가 보존 구간을 모두 적중할 때의 문서당 FP 상한 분포다(라벨 없는 본문 위 오탐 제외).", ""]
    rows = []
    for g in (*GENRES, None):
        gd = [d for d in corpus if g is None or d["genre"] == g]
        counts = [sum(s["role"] == "preserve" for s in by_doc.get(d["doc_id"], [])) for d in gd]
        rows.append(("전체" if g is None else GENRE_KO[g], len(gd), int(statistics.median(counts)),
                     _p90(counts), max(counts)))
    L += [T(["문체", "문서", "중앙값", "P90", "최대"], rows), ""]

    L += ["## 어휘 목록 자동 라벨", "",
          "`lexicon` 사유 구간의 어휘별 출현 수(상위 40개)와 전체 수다.", ""]
    lex = Counter((s["text"], s["type"], s["confuses_with"]) for s in pres if "lexicon" in s["reasons"])
    L += [T(["어휘", "유형", "혼동 대상", "구간"], [(f"`{w}`", t, c, n) for (w, t, c), n in lex.most_common(40)]), "",
          f"어휘 구간 {sum(lex.values())}개(고유 어휘 {len(lex)}개), 표식 구간 "
          f"{sum('lexicon' not in s['reasons'] for s in pres)}개.", ""]

    L += ["## 사유 태그 전체", ""]
    rc = Counter(r for s in labels for r in s["reasons"])
    L += [T(["사유", "보호", "보존", "판정 제외", "계"],
            [(r, sum(r in s["reasons"] for s in prot), sum(r in s["reasons"] for s in pres),
              sum(r in s["reasons"] for s in dc), n) for r, n in sorted(rc.items())]), ""]

    div = st["diversity"]
    L += ["## 다양성과 중복", "",
          f"구간을 유형 표식으로 바꾸고 숫자를 0으로 바꾼 문장 {div['sentences']}개 중 고유 틀 {div['unique_frames']}개"
          f"({100 * div['frame_ratio']:.1f}%), 한 틀 최대 반복 {div['max_frame_repeat']}회, 어절 3-gram 고유 비율 "
          f"{100 * div['trigram_ratio']:.1f}%, PERSON 좌우 4자 문맥 고유 비율 {100 * div['person_context_ratio']:.1f}%.", "",
          T(["비교 대상(10자 이상 문장 완전 일치)", "중복"], [(f"`{k}`", v) for k, v in st["overlaps"].items()]), "",
          T(["비교 대상(같은 유형·문자열 보호 값)", "중복"], [(f"`{k}`", v) for k, v in st["values"].items()]), ""]
    return "\n".join(L)


# ---------------------------------------------------------------- main


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", type=Path, default=HERE)
    ap.add_argument("--write-stats", action="store_true")
    args = ap.parse_args(argv)
    corpus, labels, raw = load(args.dir)
    errors = validate(corpus, labels, raw) + check_paths(args.dir)
    build = args.dir / "build.py"
    if build.exists() and any(args.dir.glob("source_*.txt")):
        builder = _module("dev7_build", build)
        c_text, l_text = builder.render(builder.load_sources(args.dir))
        if c_text != (args.dir / "corpus.jsonl").read_text(encoding="utf-8") or \
                l_text != (args.dir / "labels.jsonl").read_text(encoding="utf-8"):
            errors.append("corpus.jsonl/labels.jsonl differ from build.py output; rerun build.py")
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
