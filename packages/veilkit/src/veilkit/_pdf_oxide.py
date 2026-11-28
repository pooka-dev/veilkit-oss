"""Bounded digital PDF edits through PDF Oxide with a pikepdf projection."""

from decimal import Decimal
from io import BytesIO
from math import isfinite
from re import compile as compile_pattern
from zlib import decompressobj
from zlib import error as ZlibError

from . import pdf
from ._files import EditText, apply_edits

_NUMERIC = (int, float, Decimal)
_DRAW = frozenset(
    [
        "q",
        "Q",
        "cm",
        "BT",
        "ET",
        "Tm",
        "Td",
        "TD",
        "T*",
        "Tz",
        "Tc",
        "Tw",
        "Ts",
        "TL",
        "w",
        "J",
        "j",
        "M",
        "d",
        "m",
        "l",
        "c",
        "v",
        "y",
        "h",
        "re",
        "S",
        "s",
        "f",
        "F",
        "f*",
        "B",
        "B*",
        "b",
        "b*",
        "n",
        "G",
        "g",
        "RG",
        "rg",
        "K",
        "k",
    ]
)
_BASE_FONTS = frozenset(
    (
        "/Courier",
        "/Courier-Bold",
        "/Courier-Oblique",
        "/Courier-BoldOblique",
        "/Helvetica",
        "/Helvetica-Bold",
        "/Helvetica-Oblique",
        "/Helvetica-BoldOblique",
        "/Times-Roman",
        "/Times-Bold",
        "/Times-Italic",
        "/Times-BoldItalic",
        "/Symbol",
        "/ZapfDingbats",
    )
)
_ENCODINGS = {"/WinAnsiEncoding", "/MacRomanEncoding", "/StandardEncoding"}
_FONT_KEY = compile_pattern(r"/[A-Za-z0-9_.+-]{1,64}")


def _without_native_fills(instructions):
    operators = [str(item.operator) for item in instructions]
    if "BDC" not in operators:
        return instructions
    begin = operators.index("BDC")
    depth = 0
    if operators[0] != "q":
        raise ValueError("Unrecognized PDF Oxide page rewrite")
    for prefix, op in enumerate(operators[:begin], 1):
        depth += (op == "q") - (op == "Q")
        if depth == 0:
            break
    else:
        raise ValueError("Unrecognized PDF Oxide graphics scope")
    # PDF Oxide 0.3.78 strips glyphs and appends fills after the original scope.
    erase = ["q", "rg", "re", "f", "Q"]
    if (begin - prefix) % len(erase) or any(
        operators[index : index + len(erase)] != erase
        for index in range(prefix, begin, len(erase))
    ):
        raise ValueError("Unrecognized PDF Oxide replacement geometry")
    return instructions[:prefix] + instructions[begin:]


def _geometry(values) -> list[int | float | Decimal]:
    if len(values) != 4 or any(
        not isinstance(value, _NUMERIC) or not isfinite(value) for value in values
    ):
        raise ValueError("Invalid digital PDF page bounds")
    return list(values)


def _read_program(stream, limit: int) -> bytes:
    import pikepdf

    if not isinstance(stream, pikepdf.Stream):
        raise TypeError("PDF Oxide requires a digital page content stream")
    if set(stream.keys()) - {"/Length", "/Filter"}:
        raise ValueError("PDF Oxide encountered an unsupported content stream")
    raw = stream.read_raw_bytes()
    encoding = stream.get("/Filter")
    if encoding is None:
        decoded = raw
    elif encoding == pikepdf.Name.FlateDecode:
        decoder = decompressobj()
        decoded = decoder.decompress(raw, limit + 1)
        if len(decoded) <= limit and (not decoder.eof or decoder.unused_data):
            raise ValueError("Invalid compressed digital PDF page")
    else:
        raise ValueError("PDF Oxide encountered an unsupported content filter")
    if len(decoded) > limit:
        raise ValueError("Decoded PDF content exceeds the input limit")
    return decoded


def _project(data: bytes, *, native_output: bool = False) -> tuple[bytes, str]:
    import pikepdf

    if len(data) > pdf._FILE_LIMIT:
        raise ValueError("PDF exceeds the 16 MiB limit")
    try:
        source = pikepdf.open(BytesIO(data), attempt_recovery=False)
    except pikepdf.PdfError:
        raise ValueError("Invalid or encrypted PDF") from None
    strings: list[str] = []
    with source, pikepdf.Pdf.new() as output:
        if (
            source.is_encrypted
            or not 1 <= len(source.pages) <= pdf._PAGE_LIMIT
            or len(source.objects) > pdf._OBJECT_LIMIT
        ):
            raise ValueError("PDF exceeds the supported digital scope")
        remaining = pdf._FILE_LIMIT
        for page in source.pages:
            media = _geometry(page.mediabox)
            crop = _geometry(page.cropbox)
            rotation = page.obj.get("/Rotate", 0)
            if rotation not in (0, 90, 180, 270):
                raise ValueError("Invalid digital PDF page rotation")
            if page.obj.get("/UserUnit", 1) != 1:
                raise ValueError("PDF Oxide requires the standard PDF page unit")
            resources = page.Resources
            if set(resources.keys()) - {"/Font", "/ProcSet"}:
                raise ValueError("PDF Oxide accepts only simple digital page resources")
            fonts = pikepdf.Dictionary()
            for key, font in resources.get("/Font", pikepdf.Dictionary()).items():
                base = str(font.get("/BaseFont", ""))
                encoding = str(font.get("/Encoding", ""))
                if (
                    str(font.get("/Subtype", "")) != "/Type1"
                    or _FONT_KEY.fullmatch(key) is None
                    or base not in _BASE_FONTS
                    or encoding not in _ENCODINGS | {""}
                    or set(font.keys())
                    - {"/Type", "/Subtype", "/BaseFont", "/Encoding", "/Name"}
                ):
                    raise ValueError(
                        "PDF Oxide accepts only standard PDF font resources"
                    )
                clean = pikepdf.Dictionary(
                    Type=pikepdf.Name.Font,
                    Subtype=pikepdf.Name.Type1,
                    BaseFont=pikepdf.Name(base),
                )
                if encoding:
                    clean.Encoding = pikepdf.Name(encoding)
                fonts[key] = clean

            contents = page.obj.get("/Contents")
            streams = (
                tuple(contents) if isinstance(contents, pikepdf.Array) else (contents,)
            )
            capacity = min(remaining, pdf._CONTENT_LIMIT)
            programs = []
            for stream in streams:
                program = _read_program(stream, capacity)
                programs.append(program)
                capacity -= len(program)
                remaining -= len(program)
            page.obj.Contents = source.make_stream(b"\n".join(programs))
            instructions = pikepdf.parse_content_stream(page)
            if native_output:
                instructions = _without_native_fills(instructions)
            accepted = []
            in_text = False
            for instruction in instructions:
                operands, operator = instruction
                op = str(operator)
                if native_output and op == "EMC" and not operands:
                    continue
                if (
                    native_output
                    and op == "BDC"
                    and len(operands) == 2
                    and str(operands[0]) == "/Document"
                    and isinstance(operands[1], pikepdf.Dictionary)
                    and set(operands[1].keys()) == {"/MCID"}
                    and type(operands[1]["/MCID"]) is int
                ):
                    continue
                accepted.append(instruction)
                if op in _DRAW and all(isinstance(item, _NUMERIC) for item in operands):
                    if op in ("BT", "ET"):
                        if in_text == (op == "BT"):
                            raise ValueError("Invalid digital PDF text object")
                        in_text = op == "BT"
                    continue
                if op == "Tr" and list(operands) == [0]:
                    continue
                if (
                    op == "Tf"
                    and len(operands) == 2
                    and str(operands[0]) in fonts
                    and isinstance(operands[1], _NUMERIC)
                ):
                    continue
                if (
                    in_text
                    and op in ("Tj", "'", '"')
                    and operands
                    and isinstance(operands[-1], pikepdf.String)
                    and all(isinstance(item, _NUMERIC) for item in operands[:-1])
                ):
                    strings.append(str(operands[-1]))
                    continue
                if (
                    in_text
                    and op == "TJ"
                    and len(operands) == 1
                    and isinstance(operands[0], pikepdf.Array)
                    and all(
                        isinstance(item, (*_NUMERIC, pikepdf.String))
                        for item in operands[0]
                    )
                ):
                    strings.extend(
                        str(item)
                        for item in operands[0]
                        if isinstance(item, pikepdf.String)
                    )
                    continue
                raise ValueError("PDF Oxide encountered unsupported page instructions")
            if in_text:
                if not native_output:
                    raise ValueError("Unclosed digital PDF text object")
                accepted.append(
                    pikepdf.ContentStreamInstruction([], pikepdf.Operator("ET"))
                )

            projected = output.add_blank_page(
                page_size=(float(media[2] - media[0]), float(media[3] - media[1]))
            )
            projected.obj.MediaBox = pikepdf.Array(media)
            projected.obj.CropBox = pikepdf.Array(crop)
            projected.obj.Rotate = rotation
            projected.obj.Resources = pikepdf.Dictionary(Font=fonts)
            projected.obj.Contents = output.make_stream(
                pikepdf.unparse_content_stream(accepted)
            )
        sink = BytesIO()
        output.save(sink)
    result = sink.getvalue()
    if len(result) > pdf._FILE_LIMIT:
        raise ValueError("PDF exceeds the 16 MiB output limit")
    return result, "".join(strings)


def rewrite(data: bytes, edit: EditText, *, masking: bool) -> bytes:
    try:
        import pikepdf
        from pdf_oxide import PdfDocument
    except ImportError:
        raise ImportError("Install veilkit[pdf-oxide] to select PDF Oxide") from None

    originals: set[str] = set()
    changed_lines: set[str] = set()

    def record(text: str, whole: bool):
        edits = edit(text, whole)
        originals.update(text[start:stop] for start, stop, _ in edits)
        if edits:
            changed_lines.add(apply_edits(text, edits))
        return edits

    def snapshot(source: bytes, editor: EditText | None):
        pages = []
        remaining = pdf._TEXT_LIMIT
        extracted: list[str] = []

        def observe(text: str, whole: bool):
            if text.strip():
                extracted.append(text.strip())
            return editor(text, whole) if editor is not None else ()

        with pdf._open(source) as document:
            for page in document:
                extracted.clear()
                lines, size = pdf._plan(
                    page,
                    observe,
                    raster=False,
                    remaining=remaining,
                    require_text=masking,
                )
                remaining -= size
                visible = sorted(
                    line.strip()
                    for line in page.get_text().splitlines()
                    if line.strip()
                )
                if visible != sorted(extracted):
                    raise ValueError("PDF Oxide text extends beyond the visible page")
                drawings = [
                    pdf.pymupdf.Rect(bounds)
                    for kind, bounds in page.get_bboxlog()
                    if kind in ("fill-path", "stroke-path")
                ]
                if any(
                    line.text in changed_lines
                    and any(line.box.intersects(bounds) for bounds in drawings)
                    for line in lines
                ):
                    raise ValueError("PDF Oxide edited text overlaps page graphics")
                pages.append(
                    (
                        (page.rect.width, page.rect.height, page.rotation),
                        sorted(
                            (
                                line.text,
                                round(line.origin.x, 2),
                                round(line.origin.y, 2),
                            )
                            for line in lines
                        ),
                    )
                )
        return pages

    try:
        clean, _ = _project(data)
        expected = snapshot(clean, record)
        with PdfDocument.from_bytes(clean) as document:
            for index in range(document.page_count()):
                page = document.page(index)
                for element in page.children():
                    if element.is_text():
                        text = element.as_text()
                        edits = edit(text.text, False)
                        if edits:
                            page.set_text(text.id, apply_edits(text.text, edits))
                document.save_page(page)
            result, serialized_text = _project(document.to_bytes(), native_output=True)
        if snapshot(result, None) != expected or any(
            original in serialized_text for original in originals
        ):
            raise ValueError(
                "PDF Oxide output differs from the verified digital edit scope"
            )
        return result
    except (
        pikepdf.PdfError,
        RuntimeError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        ZlibError,
    ):
        raise ValueError("PDF Oxide could not verify this digital PDF") from None
