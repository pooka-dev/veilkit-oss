"""Time attachment handling in veil_request for a synthetic Read tool result.

Masking needs the `tesseract` command on PATH with English language data.
Each masked output is read again with Tesseract outside the timer to check
that neither synthetic contact value remains legible.
"""

import base64
from io import BytesIO
from math import ceil
from statistics import median
from time import perf_counter

from PIL import Image, ImageDraw, ImageFont
from reportlab.pdfgen.canvas import Canvas
from veilkit import Policy, ocr
from veilkit.documents import pdf
from veilkit.llm import ConversationVeil, veil_request

_EMAIL = "gateway.benchmark@example.test"
_PHONE = "010-0000-0000"
_LINES = (
    "Quarterly support notes",
    f"Contact {_EMAIL}",
    f"Phone {_PHONE}",
    "Status: open",
)


def _png() -> bytes:
    font = ImageFont.load_default(size=28)
    image = Image.new("RGB", (900, 60 + 50 * len(_LINES)), "white")
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(_LINES):
        draw.text((30, 30 + 50 * index), line, fill="black", font=font)
    output = BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def _pdf() -> bytes:
    output = BytesIO()
    canvas = Canvas(output, pagesize=(612, 792), invariant=1)
    for index, line in enumerate(_LINES):
        canvas.drawString(40, 740 - 24 * index, line)
    canvas.showPage()
    canvas.save()
    return output.getvalue()


def _request(block: dict) -> dict:
    call = {
        "type": "tool_use",
        "id": "toolu_benchmark",
        "name": "Read",
        "input": {"file_path": "/work/notes"},
        "caller": {"type": "direct"},
    }
    result = {
        "type": "tool_result",
        "tool_use_id": "toolu_benchmark",
        "content": [block],
    }
    return {
        "messages": [
            {"role": "user", "content": "Read the file."},
            {"role": "assistant", "content": [call]},
            {"role": "user", "content": [result]},
        ]
    }


def _report(label: str, samples: list[float]) -> None:
    ordered = sorted(samples)
    p95 = ordered[ceil(0.95 * len(ordered)) - 1]
    print(
        f"{label}: {len(samples)} runs, median={median(samples) * 1000:.2f} ms, "
        f"p95={p95 * 1000:.2f} ms"
    )


def _timed(function, runs: int) -> list[float]:
    samples = []
    for _ in range(runs):
        start = perf_counter()
        function()
        samples.append(perf_counter() - start)
    return samples


def main() -> None:
    recognizer = ocr.Tesseract()
    blocks = {
        "PNG": ("image", "image/png", _png()),
        "PDF": ("document", "application/pdf", _pdf()),
    }
    blocks = {
        label: {
            "type": kind,
            "source": {
                "type": "base64",
                "media_type": media_type,
                "data": base64.b64encode(data).decode(),
            },
        }
        for label, (kind, media_type, data) in blocks.items()
    }
    with ConversationVeil(policy=Policy.kr()) as room:
        request = _request(blocks["PNG"])
        for _ in range(3):
            veil_request(request, "anthropic", room)
        samples = _timed(lambda: veil_request(request, "anthropic", room), 60)
        _report("omit PNG", samples)

    def mask(request: dict, room: ConversationVeil | None = None) -> dict:
        if room is not None:
            return veil_request(
                request, "anthropic", room, attachments="mask", recognizer=recognizer
            )
        with ConversationVeil(policy=Policy.kr()) as fresh:
            return mask(request, fresh)

    for label, block in blocks.items():
        request = _request(block)
        mask(request)
        _report(f"mask {label}, new conversation", _timed(lambda: mask(request), 10))
        with ConversationVeil(policy=Policy.kr()) as room:
            mask(request, room)
            _report(
                f"mask {label}, repeated in one conversation",
                _timed(lambda: mask(request, room), 30),
            )
        masked = mask(request)["messages"][2]["content"][0]["content"][0]
        data = base64.b64decode(masked["source"]["data"])
        words = []
        if label == "PDF":
            pdf.preview_ocr(
                data, recognizer=lambda page: words.extend(recognizer(page)) or ()
            )
        else:
            words.extend(recognizer(data))
        text = " ".join(word.text for word in words)
        if _EMAIL in text or _PHONE in text or masked["type"] != block["type"]:
            raise SystemExit(f"{label}: a synthetic value remained after masking")


if __name__ == "__main__":
    main()
