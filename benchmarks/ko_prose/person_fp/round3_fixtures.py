"""Public development splits and synthetic paired references for round three."""

import json
from pathlib import Path

from ..address_start.compare import load_corpus as load_021
from ..evaluate import CORPUS_SHA, verified_bytes
from ..generalization.compare import CP04_SHA, HOLDOUT_SHA
from ..generalization.holdout.build import rows as generated_015
from ..cp04.evaluate import parse as parse_cp04
from ..line_breaks.corpora import CORPORA, load_corpus as load_022

ROOT = Path(__file__).resolve().parents[1]
CP04_TUNE = {"minutes", "mail"}
TUNE_FAMILIES = {
    "exhibit-intake",
    "enrollment-docket",
    "access-audit",
    "incident-ledger",
    "custody-log",
}
TUNE_CLUSTERS = {
    "roles-index",
    "glossary-card",
    "inventory-help",
    "public-tour",
}

PB_TEMPLATES = (
    (
        "directory",
        "공개 기관명: {}. 자료는 누구나 열람할 수 있다.",
        "작성자 {} 님의 서명은 내부 확인용이다.",
        ("도윤관", "한결원", "윤자청", "신운국", "정묘처", "조인부"),
    ),
    (
        "publisher",
        "공공기관인 {}에서 공개 자료를 배포했다.",
        "내부 발표자 {} 님은 안내문 검토를 마쳤다.",
        ("박은관", "임솔원", "권노청", "남이국", "서온처", "오서부"),
    ),
    (
        "registry",
        "{}은 명칭을 공개한 공공기관이다.",
        "검토자 {} 님은 내일 최종본에 서명한다.",
        ("문나관", "백설원", "심라청", "전희국", "강유처", "장찬부"),
    ),
    (
        "provider",
        "공개 자료 제공 기관은 {}이다.",
        "서명한 사람은 {}이다. 당사자만 그 기록을 확인했다.",
        ("우준관", "이재원", "진우청", "노선국", "배수처", "송유부"),
    ),
)


def pb_pairs():
    for family, public, protected, values in PB_TEMPLATES:
        for index, value in enumerate(values, 1):
            pair = f"{family}-{index:02d}"
            if (
                public.partition("{}")[2].startswith("은")
                and (ord(value[-1]) - 0xAC00) % 28 == 0
            ):
                public_text = public.replace("{}은", "{}는")
            else:
                public_text = public
            for tag, template, label in (
                ("public", public_text, "PUBLIC_ORG"),
                ("person", protected, "PERSON"),
            ):
                start = template.index("{}")
                span = (label, start, start + len(value))
                yield {
                    "id": f"{pair}-{tag}",
                    "family": family,
                    "pair": pair,
                    "text": template.format(value),
                    "public": [span] if tag == "public" else [],
                    "spans": [span] if tag == "person" else [],
                }


def e0_template(row):
    template = row["family"].split("-", 3)[3]
    return (
        "form" if template.startswith("form-") else template.removesuffix("-corrupted")
    )


def in_015_tune(row):
    return row["family"] in TUNE_FAMILIES or row["cluster"] in TUNE_CLUSTERS


def e0_datasets(e0: Path, split):
    tune = split == "tune"
    source = verified_bytes(e0, CORPUS_SHA)
    e0_ko = []
    forms = []
    for row in map(json.loads, source.splitlines()):
        if row["language"] != "ko":
            continue
        row["family"] = e0_template(row)
        row["public"] = row.pop("negatives")
        if tune and row["split"] == "tuning" and row["family"] == "form":
            e0_ko.append(row)
        if not tune and row["split"] == "holdout":
            (forms if row["family"] == "form" else e0_ko).append(row)
    yield "E0/ko", e0_ko
    if forms:
        yield "E0/ko-form-regression", forms

def datasets(e0: Path | None, split):
    tune = split == "tune"
    if e0 is not None:
        yield from e0_datasets(e0, split)

    cp04 = verified_bytes(ROOT / "cp04" / "corpus.txt", CP04_SHA).decode()
    yield "CP04", [
        dict(id=case_id, family=family, text=text, spans=gold, public=public)
        for case_id, family, text, gold, public in parse_cp04(cp04)
        if (family in CP04_TUNE) == tune
    ]
    source = verified_bytes(
        ROOT / "generalization" / "holdout" / "corpus.jsonl", HOLDOUT_SHA
    )
    yield "015", [
        row for row in map(json.loads, source.splitlines()) if in_015_tune(row) == tune
    ]
    yield "015/corrected", [
        row for row in generated_015(correct_particles=True) if in_015_tune(row) == tune
    ]

    if tune:
        yield "PB/pairs", list(pb_pairs())
    else:
        for suite in ("development", "reviewer"):
            yield f"021/{suite}", load_021(suite)
        for name in CORPORA:
            rows = load_022(name)
            for row in rows:
                row["public"] = []
                row["family"] = tuple(
                    tag
                    for tag in row["tags"]
                    if tag not in {"non_bmp", "token_right", "token_left"}
                )
            yield f"022/{name}", rows
