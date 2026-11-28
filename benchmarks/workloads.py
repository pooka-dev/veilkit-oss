"""Synthetic benchmark fixtures with independently defined expected outputs."""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from shutil import which
from subprocess import DEVNULL, PIPE, SubprocessError, run
from typing import Any
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from veilkit import SQLiteKeysetStore, detect_pii, pseudonymize, restore


class Unavailable(RuntimeError):
    """A selected optional capability is not installed."""


@dataclass(frozen=True, slots=True)
class Case:
    """One timed operation and its independent validation."""

    fixture: bytes
    oracle: object
    operation: Callable[[], Any]
    verify: Callable[[Any], bool]
    fixture_basis: str = "exact_input"

    @property
    def fixture_sha256(self) -> str:
        return sha256(self.fixture).hexdigest()

    @property
    def oracle_sha256(self) -> str:
        return sha256(_canonical(self.oracle)).hexdigest()


@dataclass(frozen=True, slots=True)
class Workload:
    description: str
    prepare: Callable[[Path], Case]
    modules: tuple[str, ...] = ()

    def make_case(self, directory: Path) -> Case:
        if missing := [module for module in self.modules if find_spec(module) is None]:
            raise Unavailable("Missing optional modules: " + ", ".join(missing))
        return self.prepare(directory)


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


_EMAIL = "customer@example.invalid"
_PHONE = "010-0000-0000"


def _detector_fixture(
    chunks: Sequence[tuple[str, str | None]], repetitions: int
) -> tuple[str, list[tuple[int, int, str]]]:
    text = "".join(value for value, _ in chunks) * repetitions
    expected: list[tuple[int, int, str]] = []
    position = 0
    for _ in range(repetitions):
        for value, kind in chunks:
            end = position + len(value)
            if kind is not None:
                expected.append((position, end, kind))
            position = end
    return text, expected


def _detect_case(
    chunks: Sequence[tuple[str, str | None]], repetitions: int, _: Path
) -> Case:
    text, expected = _detector_fixture(chunks, repetitions)
    return Case(
        text.encode("utf-8"),
        expected,
        partial(detect_pii, text),
        lambda found: [(m.start, m.end, m.kind) for m in found] == expected,
    )


def _token(keyset_id: str, ordinal: int) -> str:
    return f"[[veilkit:{keyset_id}:{ordinal}]]"


def _sqlite_case(directory: Path) -> Case:
    original = f"연락처 {_EMAIL} / {_PHONE}\n일반 안내 문장\n" * 40
    path = directory / "keysets.sqlite3"
    store = SQLiteKeysetStore(path, plaintext=True)

    def operation() -> tuple[str, str, str]:
        result = pseudonymize(original, store)
        reopened = SQLiteKeysetStore(path, plaintext=True)
        recovered = restore(result.text, result.keyset_id, reopened)
        return result.text, result.keyset_id, recovered

    def verify(output: tuple[str, str, str]) -> bool:
        protected, keyset_id, recovered = output
        expected = original.replace(_EMAIL, _token(keyset_id, 1)).replace(
            _PHONE, _token(keyset_id, 2)
        )
        return protected == expected and recovered == original

    return Case(
        original.encode("utf-8"),
        {
            "before": original,
            "masked": original.replace(_EMAIL, "{email}").replace(_PHONE, "{phone}"),
        },
        operation,
        verify,
    )


def _file_roundtrip(directory: Path, adapter: Any, source: bytes) -> Callable[[], Any]:
    path = directory / "keysets.sqlite3"
    store = SQLiteKeysetStore(path, plaintext=True)

    def operation() -> tuple[Any, bytes]:
        protected = adapter.pseudonymize(source, store)
        recovered = adapter.restore(
            protected.data, protected.keyset_id, SQLiteKeysetStore(path, plaintext=True)
        )
        return protected, recovered

    return operation


def _xlsx_case(directory: Path) -> Case:
    from openpyxl import Workbook, load_workbook
    from veilkit import xlsx

    rows = [
        ("연락처", "공개", "합계"),
        *((f"연락 {_EMAIL}", f"유형 {index}", "=1+1") for index in range(60)),
    ]
    book = Workbook()
    for row in rows:
        book.active.append(row)
    buffer = BytesIO()
    book.save(buffer)
    book.close()
    source = buffer.getvalue()

    def values(data: bytes) -> list[tuple[object, ...]]:
        book = load_workbook(BytesIO(data), read_only=True, data_only=False)
        try:
            return list(book.active.values)
        finally:
            book.close()

    def verify(output: tuple[Any, bytes]) -> bool:
        protected, recovered = output
        token = _token(protected.keyset_id, 1)
        expected = [
            rows[0],
            *((f"연락 {token}", label, formula) for _, label, formula in rows[1:]),
        ]
        return values(protected.data) == expected and values(recovered) == rows

    return Case(
        _canonical({"generator": "xlsx-v1", "rows": rows}),
        {"restored": rows, "masked_column": "A2:A61", "ordinal": 1},
        _file_roundtrip(directory, xlsx, source),
        verify,
        "logical_source",
    )


def _pdf_case(directory: Path) -> Case:
    from pypdf import PdfReader
    from reportlab.pdfgen.canvas import Canvas
    from veilkit import pdf

    pages = [
        [f"Record {page}-{row} {_EMAIL}" for row in range(14)] for page in range(2)
    ]
    buffer = BytesIO()
    canvas = Canvas(buffer, invariant=True)
    for lines in pages:
        for row, line in enumerate(lines):
            canvas.drawString(40, 740 - 22 * row, line)
        canvas.showPage()
    canvas.save()
    source = buffer.getvalue()

    def values(data: bytes) -> list[list[str]]:
        return [
            page.extract_text().splitlines() for page in PdfReader(BytesIO(data)).pages
        ]

    def verify(output: tuple[Any, bytes]) -> bool:
        protected, recovered = output
        token = _token(protected.keyset_id, 1)
        expected = [[line.replace(_EMAIL, token) for line in page] for page in pages]
        return values(protected.data) == expected and values(recovered) == pages

    return Case(
        source,
        {"restored": pages, "masked_matches": 28, "ordinal": 1},
        _file_roundtrip(directory, pdf, source),
        verify,
    )


def _docx_case(directory: Path) -> Case:
    from docx import Document
    from veilkit import docx

    paragraphs = [f"연락 {index} {_EMAIL} 확인" for index in range(38)]
    document = Document()
    prefix, domain = _EMAIL.split("@")
    for index in range(len(paragraphs)):
        paragraph = document.add_paragraph(f"연락 {index} ")
        paragraph.add_run(prefix).bold = True
        paragraph.add_run(f"@{domain} 확인")
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).text = _PHONE
    buffer = BytesIO()
    document.save(buffer)
    source = buffer.getvalue()

    def values(data: bytes) -> tuple[list[str], str]:
        document = Document(BytesIO(data))
        return [paragraph.text for paragraph in document.paragraphs], document.tables[
            0
        ].cell(0, 0).text

    def verify(output: tuple[Any, bytes]) -> bool:
        protected, recovered = output
        email, phone = (_token(protected.keyset_id, ordinal) for ordinal in (1, 2))
        expected = [line.replace(_EMAIL, email) for line in paragraphs], phone
        return values(protected.data) == expected and values(recovered) == (
            paragraphs,
            _PHONE,
        )

    return Case(
        _canonical({"generator": "docx-v1", "paragraphs": paragraphs, "table": _PHONE}),
        {
            "restored_paragraphs": paragraphs,
            "restored_table": _PHONE,
            "ordinals": [1, 2],
        },
        _file_roundtrip(directory, docx, source),
        verify,
        "logical_source",
    )


def _hwpx_case(directory: Path) -> Case:
    from lxml import etree
    from veilkit import hwpx

    paragraph_ns = "http://www.hancom.co.kr/hwpml/2011/paragraph"
    section_ns = "http://www.hancom.co.kr/hwpml/2011/section"
    paragraphs = [f"연락 {index} {_EMAIL} 확인" for index in range(38)]
    prefix, domain = _EMAIL.split("@")
    section = (
        f'<hs:sec xmlns:hs="{section_ns}" xmlns:hp="{paragraph_ns}">'
        + "".join(
            f"<hp:p><hp:run><hp:t>연락 {index} {prefix}</hp:t></hp:run>"
            f"<hp:run><hp:t>@{domain} 확인</hp:t></hp:run></hp:p>"
            for index in range(len(paragraphs))
        )
        + "</hs:sec>"
    )
    members = {
        "mimetype": "application/hwp+zip",
        "META-INF/container.xml": (
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
            '<rootfile full-path="Contents/content.hpf"/></rootfiles></container>'
        ),
        "Contents/content.hpf": (
            '<package xmlns="http://www.idpf.org/2007/opf/" version="3.0">'
            '<manifest><item id="section0" href="section0.xml"/></manifest>'
            '<spine><itemref idref="section0"/></spine></package>'
        ),
        "Contents/section0.xml": section,
        "Preview/PrvText.txt": _EMAIL,
    }
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            compression = ZIP_STORED if name == "mimetype" else ZIP_DEFLATED
            archive.writestr(ZipInfo(name), data, compress_type=compression)
    source = buffer.getvalue()

    def values(data: bytes) -> tuple[list[str], bool]:
        with ZipFile(BytesIO(data)) as archive:
            parsed = etree.fromstring(archive.read("Contents/section0.xml"))
            preview_removed = "Preview/PrvText.txt" not in archive.namelist()
        return [
            "".join(p.itertext()) for p in parsed.findall(f"{{{paragraph_ns}}}p")
        ], preview_removed

    def verify(output: tuple[Any, bytes]) -> bool:
        protected, recovered = output
        token = _token(protected.keyset_id, 1)
        expected = [line.replace(_EMAIL, token) for line in paragraphs]
        return values(protected.data) == (expected, True) and values(recovered) == (
            paragraphs,
            True,
        )

    return Case(
        source,
        {"restored": paragraphs, "preview_removed": True, "ordinal": 1},
        _file_roundtrip(directory, hwpx, source),
        verify,
    )


def _image_case(_: Path) -> Case:
    from PIL import Image, ImageChops
    from veilkit import image

    size = (1024, 768)
    rect = (200, 240, 480, 380)
    with Image.new("RGB", size, (67, 109, 133)) as base:
        base.paste((190, 143, 35), rect)
        buffer = BytesIO()
        base.save(buffer, format="PNG")
    source = buffer.getvalue()

    def verify(protected: bytes) -> bool:
        with (
            Image.open(BytesIO(protected)) as observed,
            Image.new("RGB", size, (67, 109, 133)) as expected,
        ):
            expected.paste((0, 0, 0), rect)
            return (
                observed.format == "PNG"
                and observed.mode == "RGB"
                and observed.size == size
                and ImageChops.difference(expected, observed).getbbox() is None
            )

    return Case(
        source,
        {"size": size, "masked_rectangle": rect, "masked_rgb": [0, 0, 0]},
        partial(image.redact, source, [image.Region(*rect)], padding=0),
        verify,
    )


def _ocr_case(_: Path) -> Case:
    from PIL import Image, ImageDraw, ImageFont
    from veilkit import image

    if which("tesseract") is None:
        raise Unavailable("No local Tesseract executable")
    try:
        installed = run(
            ["tesseract", "--list-langs"], capture_output=True, check=True, timeout=5
        ).stdout.splitlines()
    except (OSError, SubprocessError):
        raise Unavailable("Unable to list local Tesseract language data") from None
    if b"eng" not in installed:
        raise Unavailable("Missing local Tesseract eng language data")

    size = (640, 200)
    with Image.new("RGB", size, "white") as base:
        draw = ImageDraw.Draw(base)
        draw.text((50, 65), _PHONE, fill="black", font=ImageFont.load_default(size=56))
        buffer = BytesIO()
        base.save(buffer, format="PNG")
    source = buffer.getvalue()
    target = (100, 100)

    def verify(regions: list[image.Region]) -> bool:
        return (
            len(regions) == 1
            and regions[0].left <= target[0] < regions[0].right
            and regions[0].top <= target[1] < regions[0].bottom
        )

    return Case(
        source,
        {"boxes": 1, "contains_point": target},
        partial(image.detect_regions, source, language="eng", backend="tesseract"),
        verify,
    )


def tesseract_version() -> str | None:
    if which("tesseract") is None:
        return None
    try:
        output = run(
            ["tesseract", "--version"],
            stdout=PIPE,
            stderr=DEVNULL,
            check=True,
            timeout=5,
            text=True,
        ).stdout.splitlines()
    except (OSError, SubprocessError):
        return None
    return output[0] if output else None


_SHORT = (
    ("문의 ", None),
    (_EMAIL, "EMAIL"),
    (" 확인\n전화 ", None),
    (_PHONE, "PHONE"),
    (" 안내\n", None),
)
_MEDIUM = (
    (
        "운영 안내 자료. 업무 참고용 공지입니다. 검토 일정이나 담당 부서명이 포함됩니다.\n",
        None,
    ),
) * 12 + _SHORT
_DENSE = _SHORT + (
    ("담당 ", None),
    ("sample@example.org", "EMAIL"),
    (" 추가 번호 ", None),
    ("192.0.2.3", "IP"),
    (" 공개 팁\n", None),
)
_NEGATIVE = (
    ("일반 문서 내용. QA status summary. one.two.three. 전화번호 없음.\n", None),
)

WORKLOADS = {
    "detect.short": Workload(
        "Detect two labelled spans in a short text", partial(_detect_case, _SHORT, 1)
    ),
    "detect.medium": Workload(
        "Detect sparse spans in mixed Korean and ASCII text",
        partial(_detect_case, _MEDIUM, 128),
    ),
    "detect.dense": Workload(
        "Detect dense spans in mixed Korean and ASCII text",
        partial(_detect_case, _DENSE, 512),
    ),
    "detect.negative": Workload(
        "Scan mixed Korean and ASCII text with no matches",
        partial(_detect_case, _NEGATIVE, 1024),
    ),
    "sqlite.roundtrip": Workload(
        "Pseudonymize text, persist one keyset, reopen, and restore", _sqlite_case
    ),
    "xlsx.roundtrip": Workload(
        "Transform, reopen the keyset, and restore an XLSX workbook",
        _xlsx_case,
        ("openpyxl", "defusedxml"),
    ),
    "pdf.roundtrip": Workload(
        "Transform, reopen the keyset, and restore a two-page PDF",
        _pdf_case,
        ("pypdf", "reportlab"),
    ),
    "docx.roundtrip": Workload(
        "Transform, reopen the keyset, and restore a DOCX document",
        _docx_case,
        ("docx",),
    ),
    "hwpx.roundtrip": Workload(
        "Transform, reopen the keyset, and restore a HWPX document",
        _hwpx_case,
        ("lxml",),
    ),
    "image.redact": Workload(
        "Decode, paint a specified rectangle, and encode PNG", _image_case, ("PIL",)
    ),
    "image.ocr": Workload(
        "Find one telephone region with local Tesseract eng", _ocr_case, ("PIL",)
    ),
}
