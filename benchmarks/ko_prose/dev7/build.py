#!/usr/bin/env python3
"""Build corpus.jsonl and labels.jsonl from the hand-written dev7 sources.

Each source_<genre>.txt holds documents as written, with inline span markup:

    === <doc_id> <genre> <lang> <LF|CRLF>
    <document text with ⟦K|span text⟧ or ⟦K|span text|reason,reason⟧ markup>

Lines starting with %% are author notes and are dropped. K is one of
P PERSON, O ORG, A ADDRESS (protect); G PUBLIC_BODY, T TITLE, C CODE, N COMMON_NOUN,
L PUBLIC_PLACE, I ADDRESS_LIKE_ID, E EXISTING_TOKEN (preserve); p PERSON, x
ORG_PUBLIC_CONTEXT (dont_care). C and N take an optional confusion override such as
C>ORG or N>ADDRESS. After the markup is stripped, check.LEXICON entries are labeled
automatically. This script never generates text.

Usage (run from this directory):  python3 build.py
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("dev7_check", HERE / "check.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

# Split is fixed per cluster before any detector output exists (LABEL_GUIDE §3).
CLUSTERS = {
    "OFF1": "tune", "OFF2": "tune", "OFF3": "check", "OFF4": "tune", "OFF5": "check",
    "MIN1": "tune", "MIN2": "check", "MIN3": "tune", "MIN4": "check", "MIN5": "tune",
    "CON1": "tune", "CON2": "check", "CON3": "tune", "CON4": "check", "CON5": "tune",
    "CMP1": "tune", "CMP2": "check", "CMP3": "tune", "CMP4": "check", "CMP5": "tune",
    "MSG1": "tune", "MSG2": "check", "MSG3": "tune", "MSG4": "check", "MSG5": "tune",
    "PRS1": "tune", "PRS2": "check", "PRS3": "tune", "PRS4": "check", "PRS5": "tune",
    "CNS1": "tune", "CNS2": "check", "CNS3": "tune", "CNS4": "check", "CNS5": "tune",
}
CODES = {
    "P": ("PERSON", "protect", None), "O": ("ORG", "protect", None), "A": ("ADDRESS", "protect", None),
    "G": ("PUBLIC_BODY", "preserve", "ORG"), "T": ("TITLE", "preserve", "PERSON"),
    "C": ("CODE", "preserve", "ADDRESS"), "N": ("COMMON_NOUN", "preserve", "PERSON"),
    "L": ("PUBLIC_PLACE", "preserve", "ADDRESS"), "I": ("ADDRESS_LIKE_ID", "preserve", "ADDRESS"),
    "E": ("EXISTING_TOKEN", "preserve", None),
    "p": ("PERSON", "dont_care", None), "x": ("ORG_PUBLIC_CONTEXT", "dont_care", "ORG"),
}
HEADER_RE = re.compile(r"^=== (\S+) (\S+) (\S+) (LF|CRLF)$")
MARK_RE = re.compile(r"⟦([A-Za-z])(?:>([A-Z]+))?\|(.*?)(?:\|([a-z_,]+))?⟧", re.S)


def parse(source: str):
    docs = []
    current = None
    for line in source.split("\n"):
        m = HEADER_RE.match(line)
        if m:
            current = {"doc_id": m.group(1), "genre": m.group(2), "lang": m.group(3),
                       "newline": m.group(4), "lines": []}
            docs.append(current)
        elif current is not None and not line.startswith("%%"):
            current["lines"].append(line)
    out = []
    for d in docs:
        body = "\n".join(d["lines"]).strip("\n")
        if d["newline"] == "CRLF":
            body = body.replace("\n", "\r\n")
        parts, spans, pos, last = [], [], 0, 0
        for m in MARK_RE.finditer(body):
            parts.append(body[last:m.start()])
            pos += m.start() - last
            code, override, seg, reasons = m.groups()
            if code not in CODES:
                raise ValueError(f"{d['doc_id']}: unknown span code {code!r}")
            typ, role, cw = CODES[code]
            if override:
                if code not in "CN":
                    raise ValueError(f"{d['doc_id']}: confusion override only on C and N")
                cw = override
            if typ == "EXISTING_TOKEN":
                tm = check.TOKEN_RE.fullmatch(seg)
                cw = tm.group(1) if tm else None
            spans.append({"type": typ, "role": role, "confuses_with": cw, "start": pos, "end": pos + len(seg),
                          "manual": set(reasons.split(",")) if reasons else set()})
            parts.append(seg)
            pos += len(seg)
            last = m.end()
        parts.append(body[last:])
        text = "".join(parts)
        if "⟦" in text or "⟧" in text:
            raise ValueError(f"{d['doc_id']}: unbalanced markup")
        taken = [(s["start"], s["end"]) for s in spans]
        for a, b, w in check.lexicon_hits(text, taken):
            typ, cw = check.LEXICON[w]
            spans.append({"type": typ, "role": "preserve", "confuses_with": cw, "start": a, "end": b,
                          "manual": {"lexicon"}})
        out.append({**d, "text": text, "spans": spans})
    return out


def load_sources(directory: Path = HERE):
    docs = []
    for path in sorted(directory.glob("source_*.txt")):
        docs += parse(path.read_text(encoding="utf-8"))
    return docs


def _bin(n: int) -> str:
    for name, (lo, hi) in check.BINS.items():
        if lo <= n <= hi:
            return name
    return "?"


def _order(d):
    m = check.DOC_ID_RE.match(d["doc_id"])
    if not m or m.group(1) not in CLUSTERS:
        raise ValueError(f"{d['doc_id']}: unknown cluster")
    return list(CLUSTERS).index(m.group(1)), int(m.group(2))


def render(docs):
    corpus_lines, label_lines = [], []
    for d in sorted(docs, key=_order):
        cluster = check.DOC_ID_RE.match(d["doc_id"]).group(1)
        text = d["text"]
        corpus_lines.append(json.dumps({
            "doc_id": d["doc_id"], "split": CLUSTERS[cluster], "cluster": cluster, "author": check.AUTHOR,
            "genre": d["genre"], "lang": d["lang"], "length_bin": _bin(len(text)), "char_len": len(text),
            "newline": d["newline"], "text": text}, ensure_ascii=False))
        spans = sorted(d["spans"], key=lambda s: s["start"])
        for s in spans:
            s["reasons"] = sorted(s["manual"])
        for i, s in enumerate(spans, 1):
            seg = text[s["start"]:s["end"]]
            auto = check.derive_reasons(text, s, spans)
            label_lines.append(json.dumps({
                "doc_id": d["doc_id"], "span_id": f"{d['doc_id']}#{i:03d}", "type": s["type"], "role": s["role"],
                "confuses_with": s["confuses_with"], "reasons": check.ordered_reasons(s["manual"], auto),
                "pair_id": None, "line": "cross_line" if "\n" in seg else "inline", "newline": d["newline"],
                "start": s["start"], "end": s["end"], "text": seg, "components": []}, ensure_ascii=False))
    return "\n".join(corpus_lines) + "\n", "\n".join(label_lines) + "\n"


def main() -> None:
    corpus, labels = render(load_sources(HERE))
    (HERE / "corpus.jsonl").write_text(corpus, encoding="utf-8")
    (HERE / "labels.jsonl").write_text(labels, encoding="utf-8")


if __name__ == "__main__":
    main()
