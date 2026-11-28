"""Run independent synthetic qualification probes against the public Veilkit APIs."""

import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from xml.sax.saxutils import escape
from zipfile import ZIP_STORED, ZipFile

from docx import Document
from docx.oxml import OxmlElement
from openpyxl import Workbook, load_workbook
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas
from veilkit import (
    PseudonymizedFile,
    SQLiteKeysetStore,
    detect_pii,
    docx,
    hwpx,
    image,
    pdf,
    pseudonymize,
    restore,
    xlsx,
)

_CORPUS = "adapter-qualification-v1"
_FAILURES = (
    "false_rejections",
    "unexpected_acceptances",
    "invalid_rejection_types",
    "observation_errors",
    "detector_mismatches",
    "misses",
    "overmasks",
    "visible_residues",
    "raw_supported_residues",
    "scrubbed_surface_residues",
    "restore_mismatches",
)
_TOTALS = (
    "valid_inputs",
    "positive_targets",
    "negative_controls",
    "invalid_inputs",
    "expected_rejections",
    "outside_scope_controls",
    "outside_scope_residues",
    "scrubbed_surface_controls",
)


@dataclass(frozen=True, slots=True)
class TextProbe:
    name: str
    text: str
    target: str | None = None
    kind: str | None = None

    @property
    def span(self) -> tuple[int, int] | None:
        if self.target is None:
            return None
        start = self.text.index(self.target)
        return start, start + len(self.target)


@dataclass(slots=True)
class Score:
    counts: Counter[str] = field(default_factory=Counter)
    findings: list[dict[str, str]] = field(default_factory=list)

    def flag(self, metric: str, location: str) -> None:
        self.counts[metric] += 1
        self.findings.append({"metric": metric, "location": location})

    def report(self) -> dict:
        return {
            **dict.fromkeys((*_TOTALS, *_FAILURES), 0),
            **self.counts,
            "passed": not any(self.counts[metric] for metric in _FAILURES),
            "findings": self.findings,
        }


@dataclass(frozen=True, slots=True)
class TextArtifact:
    data: bytes
    probes: tuple[TextProbe, ...]
    mask: Callable[[bytes, SQLiteKeysetStore], PseudonymizedFile]
    unmask: Callable[[bytes, str, SQLiteKeysetStore], bytes]
    read_text: Callable[[bytes], tuple[str, ...]]
    read_surfaces: Callable[[bytes], tuple[bytes, ...]]
    rejection_sample: bytes
    outside_scope: tuple[str, ...] = ()
    scrubbed_surfaces: tuple[str, ...] = ()


def _recover_spans(
    masked: str, keyset: str, store: SQLiteKeysetStore
) -> tuple[str, list[tuple[int, int]]]:
    """Use the stored values to project each emitted token into source offsets."""
    token = re.compile(rf"\[\[veilkit:{re.escape(keyset)}:[1-9][0-9]*\]\]")
    spans: list[tuple[int, int]] = []
    pieces: list[str] = []
    previous = 0
    offset = 0
    for match in token.finditer(masked):
        prefix = masked[previous : match.start()]
        original = restore(match[0], keyset, store)
        start = offset + len(prefix)
        offset = start + len(original)
        spans.append((start, offset))
        pieces.extend((prefix, original))
        previous = match.end()
    pieces.append(masked[previous:])
    return "".join(pieces), spans


def _check_text(
    score: Score,
    probe: TextProbe,
    masked: str,
    restored: str,
    keyset: str,
    reopened: SQLiteKeysetStore,
) -> None:
    projected, spans = _recover_spans(masked, keyset, reopened)
    if projected != probe.text or restored != probe.text:
        score.flag("restore_mismatches", probe.name)
    expected = probe.span
    if expected is None:
        if spans:
            score.flag("overmasks", probe.name)
        return

    start, end = expected
    if any(left < start or right > end for left, right in spans):
        score.flag("overmasks", probe.name)
    covered = sum(max(0, min(end, right) - max(start, left)) for left, right in spans)
    if covered < end - start:
        score.flag("misses", probe.name)
        score.flag("visible_residues", probe.name)


def _record_probes(score: Score, probes: tuple[TextProbe, ...]) -> None:
    score.counts["positive_targets"] += sum(p.target is not None for p in probes)
    score.counts["negative_controls"] += sum(p.target is None for p in probes)


def _check_rejection(score: Score, action: Callable[[], object]) -> None:
    score.counts["invalid_inputs"] += 1
    try:
        action()
    except ValueError:
        score.counts["expected_rejections"] += 1
    except Exception as error:  # noqa: BLE001
        score.flag("invalid_rejection_types", f"invalid-input/{type(error).__name__}")
    else:
        score.flag("unexpected_acceptances", "invalid-input")


def _check_surfaces(
    score: Score, fixture: TextArtifact, surfaces: tuple[bytes, ...]
) -> None:
    def present(value: str) -> bool:
        needle = value.encode()
        return any(needle in part for part in surfaces)

    for probe in fixture.probes:
        if probe.target is not None and present(probe.target):
            score.flag("raw_supported_residues", probe.name)
    score.counts["outside_scope_controls"] = len(fixture.outside_scope)
    score.counts["outside_scope_residues"] = sum(
        present(v) for v in fixture.outside_scope
    )
    score.counts["scrubbed_surface_controls"] = len(fixture.scrubbed_surfaces)
    for index, value in enumerate(fixture.scrubbed_surfaces):
        if present(value):
            score.flag("scrubbed_surface_residues", f"excluded-copy-{index + 1}")


def _qualify_text_artifact(path: Path, fixture: TextArtifact) -> Score:
    score = Score()
    score.counts["valid_inputs"] = 1
    _record_probes(score, fixture.probes)
    store = SQLiteKeysetStore(path, plaintext=True)
    _check_rejection(score, lambda: fixture.mask(fixture.rejection_sample, store))
    try:
        masked_file = fixture.mask(fixture.data, store)
    except Exception as error:  # noqa: BLE001
        score.flag("false_rejections", f"valid-fixture/{type(error).__name__}")
        return score
    try:
        reopened = SQLiteKeysetStore(path, plaintext=True)
        restored_file = fixture.unmask(
            masked_file.data, masked_file.keyset_id, reopened
        )
        masked = fixture.read_text(masked_file.data)
        restored = fixture.read_text(restored_file)
        if len(masked) != len(fixture.probes) or len(restored) != len(fixture.probes):
            score.flag("observation_errors", "text-unit-count")
            return score
        for probe, fragment, recovered in zip(
            fixture.probes, masked, restored, strict=True
        ):
            _check_text(
                score, probe, fragment, recovered, masked_file.keyset_id, reopened
            )
        _check_surfaces(score, fixture, fixture.read_surfaces(masked_file.data))
    except Exception as error:  # noqa: BLE001
        score.flag("observation_errors", f"saved-artifact/{type(error).__name__}")
    return score


def _qualify_core(path: Path) -> Score:
    probes = (
        TextProbe(
            "email-offset",
            "🧪 안내 (lab+holdout@example.test), 보존",
            "lab+holdout@example.test",
            "EMAIL",
        ),
        TextProbe("leap-day", "검증 040229-7000007 — 합성", "040229-7000007", "RRN"),
        TextProbe(
            "international-phone",
            "배정 +82 (55) 000-7374 / 완료",
            "+82 (55) 000-7374",
            "PHONE",
        ),
        TextProbe(
            "passport-context", "여권 확인용 M711A3210 / 확인", "M711A3210", "PASSPORT"
        ),
        TextProbe(
            "ipv4-punctuation", "서버 좌표(192.0.2.47). 이어서", "192.0.2.47", "IP"
        ),
        TextProbe("invalid-day", "날짜 값 040231-4000007 만료"),
        TextProbe("invalid-network-address", "서버 좌표(192.0.2.304). 이어서"),
        TextProbe("missing-passport-context", "표본 번호 M711A3210 / 확인"),
    )
    score = Score()
    score.counts["valid_inputs"] = len(probes)
    _record_probes(score, probes)
    store = SQLiteKeysetStore(path, plaintext=True)
    _check_rejection(score, lambda: restore("ordinary", "invalid-key", store))
    for probe in probes:
        expected = [] if probe.span is None else [(*probe.span, probe.kind)]
        observed = [(m.start, m.end, m.kind) for m in detect_pii(probe.text)]
        if observed != expected:
            score.flag("detector_mismatches", probe.name)
        try:
            masked = pseudonymize(probe.text, store)
        except Exception as error:  # noqa: BLE001
            score.flag("false_rejections", f"{probe.name}/{type(error).__name__}")
            continue
        reopened = SQLiteKeysetStore(path, plaintext=True)
        restored = restore(masked.text, masked.keyset_id, reopened)
        _check_text(score, probe, masked.text, restored, masked.keyset_id, reopened)
    return score


def _zip_surfaces(data: bytes) -> tuple[bytes, ...]:
    with ZipFile(BytesIO(data)) as archive:
        return (archive.comment,) + tuple(
            part.comment + archive.read(part) for part in archive.infolist()
        )


def _xlsx_fixture() -> TextArtifact:
    probes = (
        TextProbe("visible-cell", "당번 051-000-3600 / 변경 없음", "051-000-3600"),
        TextProbe("hidden-sheet-cell", "등록번호 123-45-67891", "123-45-67891"),
        TextProbe("ordinary-cell", "회의실 값 12"),
        TextProbe("excluded-header", "excluded-header@example.test"),
        TextProbe("formula", '="workbook-formula@example.test"'),
        TextProbe("sheet-visibility", "hidden"),
    )
    metadata = "workbook-property@example.test"
    book = Workbook()
    public = book.active
    public.title = "Public"
    hidden = book.create_sheet("Archive")
    hidden.sheet_state = "hidden"
    book.properties.description = metadata
    public["B2"], hidden["B2"], public["B3"], public["B1"], public["B4"] = (
        probe.text for probe in probes[:5]
    )
    output = BytesIO()
    book.save(output)
    book.close()

    def read(data: bytes) -> tuple[str, ...]:
        workbook = load_workbook(BytesIO(data))
        try:
            public, hidden = workbook["Public"], workbook["Archive"]
            formula = public["B4"]
            return (
                public["B2"].value,
                hidden["B2"].value,
                public["B3"].value,
                public["B1"].value,
                formula.value if formula.data_type == "f" else "",
                hidden.sheet_state,
            )
        finally:
            workbook.close()

    return TextArtifact(
        output.getvalue(),
        probes,
        partial(xlsx.pseudonymize, rows=(1, 4), columns=(2, 2)),
        xlsx.restore,
        read,
        _zip_surfaces,
        b"",
        (metadata, probes[3].text, "workbook-formula@example.test"),
    )


def _pdf_fixture() -> TextArtifact:
    probes = (
        TextProbe(
            "page-one-line",
            "Desk: pilot.pdf@example.test; section A",
            "pilot.pdf@example.test",
        ),
        TextProbe("page-one-control", "Public project note"),
        TextProbe("page-two-line", "Network (198.51.100.182).", "198.51.100.182"),
    )
    markers = ("pdf-author@example.test", "pdf-annotation@example.test")
    output = BytesIO()
    canvas = Canvas(output, invariant=1)
    canvas.setAuthor(markers[0])
    canvas.drawString(40, 780, probes[0].text)
    canvas.drawString(40, 764, probes[1].text)
    canvas.linkURL(f"mailto:{markers[1]}", (40, 776, 200, 795))
    canvas.showPage()
    canvas.drawString(40, 780, probes[2].text)
    canvas.save()
    blank = BytesIO()
    blank_canvas = Canvas(blank, invariant=1)
    blank_canvas.showPage()
    blank_canvas.save()

    def read(data: bytes) -> tuple[str, ...]:
        reader = PdfReader(BytesIO(data))
        return tuple(
            line
            for page in reader.pages
            for line in page.extract_text().splitlines()
            if line.strip()
        )

    def surfaces(data: bytes) -> tuple[bytes, ...]:
        reader = PdfReader(BytesIO(data))
        streams = tuple(page.get_contents().get_data() for page in reader.pages)
        annotations = tuple(
            str(ref.get_object()).encode()
            for page in reader.pages
            for ref in page.get("/Annots", ())
        )
        return (data, str(reader.metadata).encode(), *streams, *annotations)

    return TextArtifact(
        output.getvalue(),
        probes,
        pdf.pseudonymize,
        pdf.restore,
        read,
        surfaces,
        blank.getvalue(),
        scrubbed_surfaces=markers,
    )


def _docx_fixture() -> TextArtifact:
    probes = (
        TextProbe(
            "optional-hyphen-paragraph",
            "검증 synthetic.pilot@example.test 완료",
            "synthetic.pilot@example.test",
        ),
        TextProbe("header-paragraph", "대표 전화 010-0000-4310", "010-0000-4310"),
        TextProbe("table-paragraph", "공용 회의 자료"),
    )
    metadata = "word-property@example.test"
    document = Document()
    document.core_properties.comments = metadata
    paragraph = document.add_paragraph()
    first = paragraph.add_run("검증 synth")
    first.bold = True
    first._r.append(OxmlElement("w:softHyphen"))
    paragraph.add_run("etic.pilot@example.test 완료")
    document.sections[0].header.paragraphs[0].text = probes[1].text
    document.add_table(1, 1).cell(0, 0).text = probes[2].text
    output = BytesIO()
    document.save(output)

    def read(data: bytes) -> tuple[str, ...]:
        doc = Document(BytesIO(data))
        return (
            doc.paragraphs[0].text,
            doc.sections[0].header.paragraphs[0].text,
            doc.tables[0].cell(0, 0).text,
        )

    return TextArtifact(
        output.getvalue(),
        probes,
        docx.pseudonymize,
        docx.restore,
        read,
        _zip_surfaces,
        b"",
        outside_scope=(metadata,),
    )


_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
_HS = "http://www.hancom.co.kr/hwpml/2011/section"
_OCF = "urn:oasis:names:tc:opendocument:xmlns:container"
_OPF = "http://www.idpf.org/2007/opf/"


def _hwpx_fixture() -> TextArtifact:
    probes = (
        TextProbe(
            "split-runs",
            "본문 [pilot.hwpx@example.test] 계속",
            "pilot.hwpx@example.test",
        ),
        TextProbe("second-section", "접속처: 203.0.113.201.", "203.0.113.201"),
        TextProbe("ordinary-paragraph", "회의는 금요일"),
    )
    preview = "old-preview@example.test"
    metadata = "hwpx-property@example.test"
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("mimetype", "application/hwp+zip", compress_type=ZIP_STORED)
        archive.writestr(
            "META-INF/container.xml",
            f'<container xmlns="{_OCF}"><rootfiles>'
            '<rootfile full-path="Contents/content.hpf"/>'
            '<rootfile full-path="Preview/PrvText.txt"/></rootfiles></container>',
        )
        archive.writestr(
            "Contents/content.hpf",
            f'<package xmlns="{_OPF}"><metadata><title>{metadata}</title></metadata>'
            '<manifest><item id="s0" href="section0.xml"/><item id="s1" href="section1.xml"/>'
            '</manifest><spine><itemref idref="s0"/><itemref idref="s1"/></spine></package>',
        )
        archive.writestr(
            "Contents/section0.xml",
            f'<hs:sec xmlns:hs="{_HS}" xmlns:hp="{_HP}"><hp:p>'
            "<hp:run><hp:t>본문 [pilot.</hp:t></hp:run>"
            "<hp:run><hp:t>hwpx@example.test] 계속</hp:t></hp:run></hp:p></hs:sec>",
        )
        archive.writestr(
            "Contents/section1.xml",
            f'<hs:sec xmlns:hs="{_HS}" xmlns:hp="{_HP}">'
            + "".join(
                f"<hp:p><hp:run><hp:t>{escape(item.text)}</hp:t></hp:run></hp:p>"
                for item in probes[1:]
            )
            + "</hs:sec>",
        )
        archive.writestr("Preview/PrvText.txt", preview)

    def read(data: bytes) -> tuple[str, ...]:
        paragraphs = []
        with ZipFile(BytesIO(data)) as archive:
            for number in (0, 1):
                root = ElementTree.fromstring(
                    archive.read(f"Contents/section{number}.xml")
                )
                paragraphs.extend(
                    "".join(node.itertext()) for node in root.findall(f"{{{_HP}}}p")
                )
        return tuple(paragraphs)

    return TextArtifact(
        output.getvalue(),
        probes,
        hwpx.pseudonymize,
        hwpx.restore,
        read,
        _zip_surfaces,
        b"",
        outside_scope=(metadata,),
        scrubbed_surfaces=(preview,),
    )


def _qualify_image() -> Score:
    width, height = 9, 7
    pixels = [
        (30 + x * 10, 60 + y * 10, 90, 0 if x == 0 else 255)
        for y in range(height)
        for x in range(width)
    ]
    marker = "image-property@example.test"
    source = Image.frombytes(
        "RGBA", (width, height), bytes(channel for pixel in pixels for channel in pixel)
    )
    info = PngInfo()
    info.add_text("Comment", marker)
    data = BytesIO()
    source.save(data, "PNG", pnginfo=info)
    bounds = image.Region(2, 1, 8, 4)
    score = Score()
    score.counts.update(
        valid_inputs=1,
        positive_targets=1,
        negative_controls=1,
        scrubbed_surface_controls=1,
    )
    _check_rejection(
        score, lambda: image.redact(data.getvalue(), [image.Region(9, 1, 10, 4)])
    )
    try:
        masked = image.redact(data.getvalue(), [bounds], padding=0)
    except Exception as error:  # noqa: BLE001
        score.flag("false_rejections", f"explicit-region/{type(error).__name__}")
        return score
    with Image.open(BytesIO(masked)) as result:
        if (result.format, result.mode, result.size) != ("PNG", "RGB", (width, height)):
            score.flag("observation_errors", "output-raster")
            return score
        target = []
        controls = []
        for y in range(height):
            for x in range(width):
                actual = result.getpixel((x, y))
                if 2 <= x < 8 and 1 <= y < 4:
                    target.append(actual == (0, 0, 0))
                else:
                    before = pixels[y * width + x][:3] if x else (255, 255, 255)
                    controls.append(actual == before)
        if not all(target):
            score.flag("misses", "explicit-region")
            score.flag("visible_residues", "explicit-region")
        if not all(controls):
            score.flag("overmasks", "outside-region")
        if marker.encode() in masked or marker in str(result.info):
            score.flag("scrubbed_surface_residues", "source-metadata")
    return score


def _email_delimiter_observation() -> dict:
    value = "context@example.test"
    source = "본문 {" + value + "} 계속"
    start = source.index(value)
    end = start + len(value)
    email_spans = [match for match in detect_pii(source) if match.kind == "EMAIL"]
    return {
        "case": "opening-brace-email-context",
        "intended_target_fully_covered": any(
            m.start <= start and m.end >= end for m in email_spans
        ),
        "context_codepoints_covered": sum(
            max(0, start - match.start) + max(0, match.end - end)
            for match in email_spans
        ),
    }


def run_qualification() -> dict:
    with TemporaryDirectory(prefix="veilkit-qualification-") as directory:
        path = Path(directory)
        scores = {
            "core": _qualify_core(path / "core.sqlite3"),
            "xlsx": _qualify_text_artifact(path / "xlsx.sqlite3", _xlsx_fixture()),
            "pdf": _qualify_text_artifact(path / "pdf.sqlite3", _pdf_fixture()),
            "docx": _qualify_text_artifact(path / "docx.sqlite3", _docx_fixture()),
            "hwpx": _qualify_text_artifact(path / "hwpx.sqlite3", _hwpx_fixture()),
            "image": _qualify_image(),
        }
    results = {name: score.report() for name, score in scores.items()}
    return {
        "corpus": _CORPUS,
        "passed": all(result["passed"] for result in results.values()),
        "formats": results,
        "boundary_observation": _email_delimiter_observation(),
    }


def main() -> int:
    report = run_qualification()
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
