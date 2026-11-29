"""Verify the benchmark's scoring, bundle failures, and review integration."""

import argparse
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from veilkit import PiiMatch, SQLiteKeysetStore, unveil, veil

from .candidates import STRIDE, WINDOW, Candidate, decode_bio, merge_hybrid
from .compare import assess, checked_spans


def scoring():
    text = "e\u0301 📝 새빛실 203호"
    matches = [PiiMatch(5, 7, "ADDRESS"), PiiMatch(9, 13, "ORG")]
    row = {
        "id": "smoke",
        "text": text,
        "spans": [("ADDRESS", 5, 8)],
        "public": [("PUBLIC_CODE", 9, 13)],
        "language": "ko",
        "region": "KR",
        "marked": False,
        "family": "smoke",
        "cluster": "smoke",
    }
    result = assess(row, lambda *_: matches)
    assert result["tp"] == [] and result["fp"] == [("ADDRESS", 5, 7), ("ORG", 9, 13)]
    assert result["fn"] == result["partial"] == [("ADDRESS", 5, 8)]
    assert result["public_hits"] == [("PUBLIC_CODE", 9, 13)]
    assert assess(row, lambda *_: [PiiMatch(0, 100, "ORG")])["error"] == "offset"

    bio = [("B-ADDR", 5, 6), ("I-ADDR", 6, 7), ("O", 7, 8), ("I-ORG", 9, 13)]
    assert list(decode_bio(bio)) == matches
    rules = [
        PiiMatch(5, 8, "ADDRESS"),
        PiiMatch(9, 12, "NAME"),
        PiiMatch(15, 18, "NAME"),
    ]
    assert merge_hybrid(matches, rules) == [
        rules[0],
        matches[1],
        PiiMatch(15, 18, "NAME"),
    ]


def bundle_integrity(bundle, temporary):
    candidate = Candidate("B", bundle)
    model = candidate.model
    assert model.session.get_providers() == ["CPUExecutionProvider"]
    text = "📝 e\u0301 물무늬 월간표의 확인란을 열었다. 다솜. 가방 · 203호\n" * 60
    offsets = [(start, end) for _, start, end in model.tokens(text)]
    model.tokenizer.no_truncation()
    complete = model.tokenizer.encode(text)
    assert len(offsets) > WINDOW * 2
    assert offsets == [
        offset
        for offset, special in zip(
            complete.offsets, complete.special_tokens_mask, strict=True
        )
        if not special
    ]
    model.tokenizer.enable_truncation(max_length=WINDOW, stride=STRIDE)

    bad = temporary / "bundle"
    bad.mkdir()
    try:
        Candidate("B", bad)
    except ValueError as error:
        assert "manifest.json" in str(error)
    else:
        raise AssertionError("Missing manifest did not fail")
    for path in bundle.iterdir():
        if path.is_file():
            shutil.copyfile(path, bad / path.name)
    with (bad / "model.onnx").open("r+b") as stream:
        first = stream.read(1)[0]
        stream.seek(0)
        stream.write(bytes([first ^ 1]))
    try:
        Candidate("C", bad)
    except ValueError as error:
        assert "Bundle hash mismatch: model.onnx" == str(error)
    else:
        raise AssertionError("Tampered model did not fail")


def round_trip(names, bundle, store, review):
    prior = veil("previous@example.test", store)
    text = f"e\u0301 📝 작성자 김다온님 {prior.text} 박새봄 팀장. 별오름재단 자료. 서울시 성북구 달빛길 42이다. 새 메일 test@example.test"
    start = text.index(prior.text)
    end = start + len(prior.text)
    off = Candidate("off")
    original = off(text)
    assert any(
        match.kind == "EMAIL" and text[match.start : match.end] == "test@example.test"
        for match in original
    )
    for name in names:
        candidate = Candidate(name, bundle)
        matches = candidate(text)
        assert set(original).issubset(matches)
        assert all(match.end <= start or match.start >= end for match in matches)
        checked_spans(text, matches)

        def proposals(value, matches=matches):
            assert value == text
            return [match for match in matches if match not in original]

        options = (
            {"policy": candidate.rules}
            if name == "A"
            else {"policy": off.off, "detector": proposals}
        )
        for mode in ("key", "length"):
            if review:
                from veilkit import analyze_text, apply_text_review, approve_text_review

                version = "synthetic-015"
                plan = analyze_text(
                    text, policy_version=version, token_mode=mode, **options
                )
                assert [
                    PiiMatch(p.start, p.end, p.kind) for p in plan.candidates
                ] == matches
                for proposal in plan.candidates:
                    match = PiiMatch(proposal.start, proposal.end, proposal.kind)
                    source = (
                        "custom"
                        if name in {"B", "C"} and match not in original
                        else "builtin"
                    )
                    assert proposal.sources == (source,)
                approved = approve_text_review(text, plan, policy_version=version)
                masked = apply_text_review(
                    text, approved, store, policy_version=version
                )
                assert [
                    (span.source_start, span.source_end, span.kind)
                    for span in masked.spans
                ] == [(match.start, match.end, match.kind) for match in matches]
            else:
                masked = veil(text, store, token_mode=mode, **options)
            assert prior.text in masked.text
            assert unveil(masked.text, masked.keyset_id, store, token_mode=mode) == text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--review", action="store_true")
    args = parser.parse_args()
    scoring()
    with TemporaryDirectory() as directory:
        temporary = Path(directory)
        names = ("A", "B", "C") if args.bundle else ("A",)
        if args.bundle:
            bundle_integrity(args.bundle, temporary)
        store = SQLiteKeysetStore(temporary / "synthetic.sqlite3", plaintext=True)
        round_trip(names, args.bundle, store, args.review)
    print(json.dumps({"profiles": names, "review": args.review, "status": "passed"}))


if __name__ == "__main__":
    main()
