"""Generate synthetic ZIP/OWPML probes for HWPX reviewed-share verification."""

import argparse
import json
import struct
import zlib
from io import BytesIO
from pathlib import Path
from unicodedata import normalize
from zipfile import ZipFile, ZipInfo

MARKERS = {
    name: f"e1-{name}@example.org"
    for name in (
        "body", "table", "header", "footer", "footnote", "memo", "memo-property",
        "author", "preview-text", "preview-image", "revision-author", "deleted-text",
        "archive-comment", "member-comment", "embedded-image",
    )
}
MARKERS["normalized-metadata"] = "합성검증"

PUBLIC_TEXT = "공개 회의 일정"
HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HS = "http://www.hancom.co.kr/hwpml/2011/section"
HH = "http://www.hancom.co.kr/hwpml/2011/head"
OPF = "http://www.idpf.org/2007/opf/"
OCF = "urn:oasis:names:tc:opendocument:xmlns:container"
ODF = "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"


def paragraph(*runs, style=0):
    return f'<hp:p paraPrIDRef="{style}">' + "".join(runs) + "</hp:p>"


def run(value, style=0):
    return f'<hp:run charPrIDRef="{style}"><hp:t>{value}</hp:t></hp:run>'


def paragraphs_with_markers():
    local, domain = MARKERS["body"].split("@")
    body = paragraph(run(f"{PUBLIC_TEXT} {local}@", 4), run(domain, 5), style=2)
    table = paragraph(
        '<hp:run><hp:tbl rowCnt="1" colCnt="1"><hp:tr><hp:tc><hp:subList>'
        + paragraph(run(MARKERS["table"]))
        + '</hp:subList><hp:cellAddr colAddr="0" rowAddr="0"/>'
        '</hp:tc></hp:tr></hp:tbl></hp:run>'
    )
    controls = "".join(
        f"<hp:ctrl><hp:{tag} {attributes}><hp:subList>"
        + paragraph(run(MARKERS[marker]))
        + f"</hp:subList></hp:{tag}></hp:ctrl>"
        for tag, attributes, marker in (
            ("header", 'id="1" applyPageType="BOTH"', "header"),
            ("footer", 'id="2" applyPageType="BOTH"', "footer"),
            ("footNote", 'number="1"', "footnote"),
        )
    )
    memo = (
        '<hp:ctrl><hp:fieldBegin id="3" type="MEMO" fieldid="3">'
        '<hp:parameters cnt="1" name="memo">'
        f'<hp:stringParam name="Author">{MARKERS["memo-property"]}</hp:stringParam>'
        '</hp:parameters><hp:subList>' + paragraph(run(MARKERS["memo"]))
        + '</hp:subList></hp:fieldBegin></hp:ctrl>'
        '<hp:ctrl><hp:fieldEnd beginIDRef="3" fieldid="3"/></hp:ctrl>'
    )
    deleted = paragraph(
        run(
            f'<hp:deleteBegin Id="1" TcId="1"/>{MARKERS["deleted-text"]}'
            '<hp:deleteEnd Id="1" TcId="1"/>'
        )
    )
    return body + table + paragraph(f"<hp:run>{controls}{memo}</hp:run>") + deleted


def png_with_text(marker):
    def chunk(kind, data):
        checksum = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + checksum

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 0, 0, 0, 0))
        + chunk(b"tEXt", b"Synthetic marker\0" + marker.encode("ascii"))
        + chunk(b"IDAT", zlib.compress((b"\0" + b"\xff" * 8) * 8, level=0))
        + chunk(b"IEND", b"")
    )


def package(case):
    section = paragraph(run(PUBLIC_TEXT))
    resources = {}
    references = ""
    rootfiles = '<ocf:rootfile full-path="Contents/content.hpf"/>'
    spine = '<opf:itemref idref="section0"/>'
    metadata = ""
    history = ""
    if case == "seeded-surfaces":
        section = paragraphs_with_markers()
        resources = {
            "Preview/PrvText.txt": b"\xff\xfe" + MARKERS["preview-text"].encode("utf-16-le"),
            "Preview/PrvImage.png": png_with_text(MARKERS["preview-image"]),
        }
        rootfiles += '<ocf:rootfile full-path="Preview/PrvText.txt" media-type="text/plain"/>'
        references = '<opf:item id="preview" href="../Preview/PrvText.txt" media-type="text/plain"/>'
        spine += '<opf:itemref idref="preview"/>'
        escaped_author = MARKERS["author"].replace("@", "&#64;")
        decomposed = normalize("NFD", MARKERS["normalized-metadata"])
        metadata = (
            f'<opf:metadata><opf:meta name="creator">{escaped_author}</opf:meta>'
            f'<opf:meta name="subject" content="{decomposed}"/></opf:metadata>'
        )
        history = (
            '<hh:refList><hh:trackChanges itemCnt="1">'
            '<hh:trackChange type="DELETE" authorID="1" id="1" hide="1"/>'
            '</hh:trackChanges><hh:trackChangeAuthors itemCnt="1">'
            f'<hh:trackChangeAuthor id="1" name="{MARKERS["revision-author"]}"/>'
            '</hh:trackChangeAuthors></hh:refList>'
        )
    elif case == "embedded-image":
        resources = {"BinData/image1.png": png_with_text(MARKERS["embedded-image"])}
        references = '<opf:item id="image1" href="../BinData/image1.png" media-type="image/png"/>'
        section += paragraph('<hp:run><hp:pic><hc:img binaryItemIDRef="image1"/></hp:pic></hp:run>')

    manifest = "".join(f'<odf:file-entry odf:full-path="{name}"/>' for name in resources)
    parts = {
        "mimetype": b"application/hwp+zip",
        "META-INF/container.xml": (
            f'<ocf:container xmlns:ocf="{OCF}"><ocf:rootfiles>{rootfiles}'
            '</ocf:rootfiles></ocf:container>'
        ),
        "META-INF/manifest.xml": f'<odf:manifest xmlns:odf="{ODF}">{manifest}</odf:manifest>',
        "Contents/content.hpf": (
            f'<opf:package xmlns:opf="{OPF}">{metadata}<opf:manifest>'
            '<opf:item id="header" href="header.xml" media-type="application/xml"/>'
            '<opf:item id="section0" href="section0.xml" media-type="application/xml"/>'
            f'{references}</opf:manifest><opf:spine>{spine}</opf:spine></opf:package>'
        ),
        "Contents/header.xml": f'<hh:head xmlns:hh="{HH}">{history}</hh:head>',
        "Contents/section0.xml": (
            f'<hs:sec xmlns:hs="{HS}" xmlns:hp="{HP}" '
            f'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core">{section}</hs:sec>'
        ),
        **resources,
    }
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        if case == "seeded-surfaces":
            archive.comment = MARKERS["archive-comment"].encode("ascii")
        for name, data in parts.items():
            info = ZipInfo(name)
            if case == "seeded-surfaces" and name == "Contents/header.xml":
                info.comment = MARKERS["member-comment"].encode("ascii")
            archive.writestr(info, data)
    return output.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output
    output.mkdir(parents=True, exist_ok=True)
    for case in ("clean-control", "seeded-surfaces", "embedded-image"):
        (output / f"{case}.hwpx").write_bytes(package(case))
    manifest = json.dumps(MARKERS, ensure_ascii=False, indent=2, sort_keys=True)
    (output / "markers.json").write_bytes((manifest + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
