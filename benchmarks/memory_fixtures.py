"""Generate synthetic CPU memory qualification inputs outside the measured process."""

import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

XLSX_ROWS = (20_000, 100_000)
LIMIT_BYTES = 1_000_000_000
XLSX_COLUMNS = 8
DOC_PARAGRAPHS = 2_000
PDF_PAGES = 100
PDF_LINES = 20
IMAGE_SIZE = (5_000, 4_000)
PHONE = "010-0000-0000"
PARAGRAPH_NS = "http://www.hancom.co.kr/hwpml/2011/paragraph"


def xlsx_row(index: int) -> tuple:
    if index == 0:
        return (
            "Contact",
            "Label",
            "State",
            "Note",
            "Count",
            "Active",
            "Index",
            "Group",
        )
    return (
        f"u{index}@example.invalid",
        f"고객 {index}",
        "Pending",
        "Review",
        index * 2,
        bool(index % 2),
        index,
        index % 19,
    )


def doc_line(index: int) -> str:
    return f"Case {index}: contact u{index}@example.invalid"


def _xlsx(path: Path, rows: int) -> None:
    from openpyxl import Workbook

    book = Workbook(write_only=True)
    sheet = book.create_sheet("Data")
    for index in range(rows + 1):
        sheet.append(xlsx_row(index))
    book.save(path)


def _documents(directory: Path) -> None:
    import pymupdf
    from docx import Document

    doc = Document()
    for index in range(1, DOC_PARAGRAPHS + 1):
        doc.add_paragraph(doc_line(index))
    doc.save(directory / "letters.docx")

    with pymupdf.open() as pdf:
        for page_index in range(PDF_PAGES):
            page = pdf.new_page()
            for row in range(PDF_LINES):
                page.insert_text(
                    (40, 62 + 23 * row), doc_line(page_index * PDF_LINES + row + 1)
                )
        pdf.save(directory / "report.pdf", no_new_id=True)

    paragraphs = "".join(
        f"<hp:p><hp:run><hp:t>{doc_line(index)}</hp:t></hp:run></hp:p>"
        for index in range(1, DOC_PARAGRAPHS + 1)
    )
    section = (
        f'<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
        f'xmlns:hp="{PARAGRAPH_NS}">{paragraphs}</hs:sec>'
    )
    members = {
        "mimetype": "application/hwp+zip",
        "META-INF/container.xml": (
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="Contents/content.hpf"/></rootfiles></container>'
        ),
        "Contents/content.hpf": (
            '<package xmlns="http://www.idpf.org/2007/opf/" version="3.0">'
            '<manifest><item id="section0" href="section0.xml"/></manifest>'
            '<spine><itemref idref="section0"/></spine></package>'
        ),
        "Contents/section0.xml": section,
    }
    with ZipFile(directory / "letters.hwpx", "w") as archive:
        for filename, data in members.items():
            compression = ZIP_STORED if filename == "mimetype" else ZIP_DEFLATED
            archive.writestr(ZipInfo(filename), data, compress_type=compression)


def _image(directory: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    points = []
    font = ImageFont.load_default(size=56)
    with Image.new("RGB", IMAGE_SIZE, "white") as image:
        draw = ImageDraw.Draw(image)
        for y in range(140, 3_800, 150):
            draw.text((140, y), "Synthetic contact sheet", fill="black", font=font)
        for index, y in enumerate((140, 890, 1_640, 2_390, 3_140)):
            location = (1_380, y)
            draw.text(location, PHONE, fill="black", font=font)
            left, top, right, bottom = draw.textbbox(location, PHONE, font=font)
            middle = (top + bottom) // 2
            x = next(
                x
                for x in range(left + 20, right - 20)
                if image.getpixel((x, middle)) == (255, 255, 255)
            )
            points.append((x, middle))
            draw.text((2_400, y), f"Page marker {index}", fill="black", font=font)
        image.save(directory / "contacts.png")
    (directory / "ocr-points.json").write_text(json.dumps(points), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    for rows in XLSX_ROWS:
        _xlsx(args.directory / f"rows-{rows}.xlsx", rows)
    _documents(args.directory)
    _image(args.directory)


if __name__ == "__main__":
    main()
