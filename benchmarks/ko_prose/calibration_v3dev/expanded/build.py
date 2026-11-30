#!/usr/bin/env python3
"""Build corpus.jsonl and labels.jsonl from the hand-written sources.

source.txt (author A) and source_b.txt (author B) hold each document as written,
with inline span markup:

    === <doc_id> <genre> <lang> <LF|CRLF>
    <document text with ⟦T|span text⟧ or ⟦T|span text|reason,reason⟧ markup>

T is one of P (PERSON protect), O (ORG protect), A (ADDRESS protect), B (PB preserve),
C (CODE preserve; C>PERSON or C>ORG overrides the default confuses_with ADDRESS),
E (EXISTING_TOKEN preserve), p (PERSON don't-care), x (ORG_PUBLIC_CONTEXT don't-care).
This script only strips markup and computes offsets; it does not generate text.

Usage (run from this directory):  python3 build.py
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import check

HERE = Path(__file__).resolve().parent

CLUSTERS = {
    "GOV1": "tune", "MIN1": "tune", "CMP1": "tune", "LST1": "tune", "MIX1": "tune",
    "GOV2": "check", "MIN2": "check", "CMP2": "check", "LST2": "check", "MIX2": "check",
    "CON": "check", "PRS": "check",
    "BGV1": "tune", "BMX1": "tune", "BMN2": "check", "BCT2": "check",
}
SOURCES = {"A": "source.txt", "B": "source_b.txt"}
CODES = {
    "P": ("PERSON", "protect", None), "O": ("ORG", "protect", None), "A": ("ADDRESS", "protect", None),
    "B": ("PB", "preserve", "ORG"), "C": ("CODE", "preserve", "ADDRESS"), "E": ("EXISTING_TOKEN", "preserve", None),
    "p": ("PERSON", "dont_care", None), "x": ("ORG_PUBLIC_CONTEXT", "dont_care", "ORG"),
}
HEADER_RE = re.compile(r"^=== (\S+) (\S+) (\S+) (LF|CRLF)$")
MARK_RE = re.compile(r"⟦([A-Za-z])(?:>([A-Z]+))?\|(.*?)(?:\|([a-z_,]+))?⟧", re.S)


def parse(source: str, author: str = "A"):
    docs = []
    current = None
    for line in source.split("\n"):
        m = HEADER_RE.match(line)
        if m:
            current = {"doc_id": m.group(1), "genre": m.group(2), "lang": m.group(3),
                       "newline": m.group(4), "lines": []}
            docs.append(current)
        elif current is not None:
            current["lines"].append(line)
    out = []
    for d in docs:
        body = "\n".join(d["lines"]).strip("\n")
        if d["newline"] == "CRLF":
            body = body.replace("\n", "\r\n")
        text_parts, spans, pos, last = [], [], 0, 0
        for m in MARK_RE.finditer(body):
            text_parts.append(body[last:m.start()])
            pos += m.start() - last
            code, override, seg, reasons = m.group(1), m.group(2), m.group(3), m.group(4)
            if code not in CODES:
                raise ValueError(f"{d['doc_id']}: unknown span code {code!r}")
            typ, role, cw = CODES[code]
            if override:
                cw = override
            if typ == "EXISTING_TOKEN":
                tm = check.TOKEN_RE.fullmatch(seg)
                cw = tm.group(1) if tm else None
            spans.append({"type": typ, "role": role, "confuses_with": cw, "start": pos, "end": pos + len(seg),
                          "manual": set(reasons.split(",")) if reasons else set()})
            text_parts.append(seg)
            pos += len(seg)
            last = m.end()
        text_parts.append(body[last:])
        text = "".join(text_parts)
        if "⟦" in text or "⟧" in text:
            raise ValueError(f"{d['doc_id']}: unbalanced markup")
        out.append({**d, "author": author, "text": text, "spans": spans})
    return out


def load_sources(directory: Path = HERE):
    docs = []
    for author, name in SOURCES.items():
        path = directory / name
        if path.exists():
            docs += parse(path.read_text(encoding="utf-8"), author)
    return docs


def _bin(n: int) -> str:
    for name, (lo, hi) in check.BINS.items():
        if lo <= n <= hi:
            return name
    return "?"


def _order(d):
    m = check.DOC_ID_RE.match(d["doc_id"])
    return list(CLUSTERS).index(m.group(1)), int(m.group(2))


def render(docs):
    corpus_lines, label_lines = [], []
    for d in sorted(docs, key=_order):
        cluster = check.DOC_ID_RE.match(d["doc_id"]).group(1)
        text = d["text"]
        corpus_lines.append(json.dumps({
            "doc_id": d["doc_id"], "split": CLUSTERS[cluster], "cluster": cluster, "author": d["author"],
            "genre": d["genre"],
            "lang": d["lang"], "length_bin": _bin(len(text)), "char_len": len(text), "newline": d["newline"],
            "text": text}, ensure_ascii=False))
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
