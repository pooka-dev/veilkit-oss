"""Run a loopback gateway that veils Anthropic or OpenAI model requests."""

from __future__ import annotations

import argparse
import hmac
import http.client
import json
import os
import re
from collections import OrderedDict
from collections.abc import Collection, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from typing import Literal
from urllib.parse import urlsplit

from ._custom_rules import Allowlist, GlossaryMatcher, _validate_kind
from ._packs import PACK_NAMES, PackName
from ._policy import Policy, Region, _check_policy
from .llm import ConversationVeil, StreamUnveiler, veil_request
from .llm._attachments import check
from .llm._conversation import NumericMode
from .llm._requests import Attachments, Provider, remember_response
from .llm._responses import Mode, ResponseStream, restore_response
from .ocr import Recognizer, Tesseract

_LIMIT = 4 * 1024 * 1024
# Inline images and PDFs make requests larger than responses.
_REQUEST_LIMIT = 32 * 1024 * 1024
_STREAM_LIMIT = 8 * _LIMIT
_DISPLAY_ENV = "VEILKIT_DISPLAY_TOKEN"
_MODES = ("display", "tools", "full", "none")
# Open MessageDisplay streams per gateway; the oldest is dropped first.
_DISPLAY_STREAMS = 64
_STREAM_ID = re.compile(r"[!-~]{1,256}")
_MODEL_PATHS: dict[str, dict[str, Provider]] = {
    "anthropic": {
        "/v1/messages": "anthropic",
        "/v1/messages/count_tokens": "anthropic",
    },
    "openai": {
        "/v1/responses": "openai-responses",
        "/responses": "openai-responses",
        "/v1/chat/completions": "openai-chat",
        "/chat/completions": "openai-chat",
    },
}
_FORWARD = (
    "Authorization",
    "X-Api-Key",
    "Anthropic-Version",
    "Anthropic-Beta",
    "OpenAI-Organization",
    "OpenAI-Project",
    "OpenAI-Beta",
    "ChatGPT-Account-ID",
)
_DONE = {"message_stop", "response.completed", "response.incomplete", "response.done"}
_FAILED = {"error", "response.failed"}
_EVENT_NAME = re.compile(r"[a-zA-Z0-9_.-]*")


def _invalid_number(_value):
    raise ValueError("Non-finite JSON value.")


def _json(data: bytes):
    return json.loads(data, parse_constant=_invalid_number)


def _encoded(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def _events(response: http.client.HTTPResponse):
    name = ""
    chunks = []
    size = 0
    total = 0
    while line := response.readline(_LIMIT + 1):
        size += len(line)
        total += len(line)
        if size > _LIMIT or total > _STREAM_LIMIT:
            raise ValueError("The upstream event exceeded its size limit.")
        line = line.rstrip(b"\r\n")
        if not line:
            if chunks:
                yield name, b"\n".join(chunks)
            name, chunks, size = "", [], 0
        elif line.startswith(b"event:"):
            name = line[6:].strip().decode("ascii")
            if not _EVENT_NAME.fullmatch(name):
                raise ValueError("Invalid upstream event name.")
        elif line.startswith(b"data:"):
            chunks.append(line[5:].lstrip(b" "))
    if chunks:
        raise ValueError("The upstream stream ended in an incomplete event.")


@dataclass(slots=True, eq=False)
class _DisplayStream:
    room: ConversationVeil
    unveiler: StreamUnveiler
    index: int


class Gateway(ThreadingHTTPServer):
    """Serve one conversation over loopback with an explicit upstream."""

    daemon_threads = True

    def __init__(
        self,
        port: int,
        *,
        provider: str,
        upstream: str,
        mode: Mode | None = None,
        display_token: str | None = None,
        attachments: Attachments = "omit",
        recognizer: Recognizer | None = None,
        policy: Policy | None = None,
        token_mode: Literal["key", "semantic"] = "key",
        numeric_mode: NumericMode = "reject",
        numeric_keys: Collection[str] = (),
        repeat_kinds: Collection[str] | None = None,
    ) -> None:
        _check_policy(policy)
        if provider not in _MODEL_PATHS:
            raise ValueError("Unsupported model provider.")
        if attachments not in ("omit", "reject", "mask"):
            raise ValueError("Choose omit, reject, or mask for attachments.")
        if attachments == "mask":
            if recognizer is None:
                raise ValueError("Masking attachments needs an OCR recognizer.")
            check(recognizer)
        mode = (
            mode
            if mode is not None
            else ("display" if provider == "anthropic" else "tools")
        )
        if mode not in _MODES or (
            mode == "display" and provider != "anthropic"
        ):
            raise ValueError("Invalid response mode for this provider.")
        if numeric_mode == "preserve_type" and mode == "none":
            # Local tools would otherwise run with synthetic numbers.
            raise ValueError("Synthetic numbers need a mode that restores tool inputs.")
        if mode == "display" and (
            display_token is None or not re.fullmatch(r"[!-~]{32,128}", display_token)
        ):
            raise ValueError(f"Provide a random {_DISPLAY_ENV} for the display hook.")
        target = urlsplit(upstream)
        if (
            target.scheme not in {"http", "https"}
            or not target.hostname
            or target.username is not None
            or target.password is not None
            or target.query
            or target.fragment
            or (target.scheme == "http" and target.hostname not in {"127.0.0.1", "::1"})
        ):
            raise ValueError(
                "Choose an HTTPS upstream or a loopback HTTP test endpoint."
            )
        self.provider = provider
        self.mode = mode
        self.target = target
        self.display_token = display_token
        self.attachments = attachments
        self.recognizer = recognizer
        self.policy = policy
        self.room = ConversationVeil(
            policy=policy,
            token_mode=token_mode,
            numeric_mode=numeric_mode,
            numeric_keys=numeric_keys,
            repeat_kinds=repeat_kinds,
        )
        self.room_options = {
            "policy": policy,
            "token_mode": token_mode,
            "numeric_mode": numeric_mode,
            "numeric_keys": tuple(numeric_keys),
            "repeat_kinds": None if repeat_kinds is None else tuple(repeat_kinds),
        }
        self.request_lock = Lock()
        self.display_lock = Lock()
        self.display_streams: OrderedDict[str, _DisplayStream] = OrderedDict()
        super().__init__(("127.0.0.1", port), _Handler)

    def clear_room(self) -> None:
        with self.display_lock:
            self.display_streams.clear()
            self.room.close()
            self.room = ConversationVeil(**self.room_options)

    def server_close(self) -> None:
        with self.display_lock:
            self.display_streams.clear()
        self.room.close()
        super().server_close()

    def display_text(
        self, stream: str | None, index: int | None, text: str, final: bool
    ) -> str:
        """Restore one display batch, keeping a cut token for the next batch."""
        if stream is None:
            # Display text stays on screen; the client history keeps the tokens.
            return self.room._restore(text, _promote=False)
        with self.display_lock:
            state = self.display_streams.pop(stream, None)
            if (
                state is None
                or state.room is not self.room
                or (index is not None and index != state.index)
            ):
                # A missing or skipped batch was shown unchanged; start over.
                state = _DisplayStream(self.room, StreamUnveiler(self.room, _promote=False), 0)
            restored = state.unveiler.feed(text, final=final)
            if not final and text and not restored:
                # Claude Code documents omitting displayContent, not an empty one,
                # so a batch that is only a cut token is shown as it arrived.
                restored = state.unveiler._pending
                state.unveiler = StreamUnveiler(self.room, _promote=False)
            if not final:
                state.index = (index if index is not None else state.index) + 1
                self.display_streams[stream] = state
                while len(self.display_streams) > _DISPLAY_STREAMS:
                    self.display_streams.popitem(last=False)
            return restored

    def handle_error(self, request, client_address) -> None:
        # The default BaseServer traceback can include data from an upstream protocol error.
        return

    def connect(self):
        connection = (
            http.client.HTTPSConnection
            if self.target.scheme == "https"
            else http.client.HTTPConnection
        )
        return connection(self.target.hostname, self.target.port, timeout=60)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Gateway

    def log_message(self, format, *args) -> None:
        return

    def setup(self) -> None:
        self.request.settimeout(60)
        super().setup()

    def _allowed(self) -> bool:
        port = self.server.server_port
        return self.headers.get("Host", "") in {
            f"127.0.0.1:{port}",
            f"localhost:{port}",
        } and not self.headers.get("Origin")

    def send_error(self, code, message=None, explain=None) -> None:
        self._send(code, {"error": "Invalid gateway request."})

    def _send(self, status: int, body: dict) -> None:
        self._send_json(status, _encoded(body))

    def _send_json(self, status: int, data: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(data)

    def _read(self) -> dict:
        if (
            self.headers.get("Transfer-Encoding")
            or len(self.headers.get_all("Content-Length", [])) != 1
        ):
            raise ValueError("Unsupported request framing.")
        length = int(self.headers["Content-Length"])
        if not 0 < length <= _REQUEST_LIMIT:
            raise ValueError("Invalid request length.")
        received = self.rfile.read(length)
        if len(received) != length:
            raise ValueError("Incomplete request.")
        value = _json(received)
        if not isinstance(value, dict):
            raise TypeError("Expected an object.")
        return value

    def _display(self) -> None:
        expected = self.server.display_token
        received = self.headers.get("X-VeilKit-Display-Token", "")
        if (
            self.server.mode != "display"
            or expected is None
            or not hmac.compare_digest(received.encode(), expected.encode())
        ):
            self._send(403, {"error": "Display hook authentication failed."})
            return
        try:
            body = self._read()
            text = body.get("text")
            stream = body.get("stream")
            index = body.get("index")
            final = body.get("final", True)
            if (
                not isinstance(text, str)
                or not (stream is None or isinstance(stream, str))
                or (stream is not None and not _STREAM_ID.fullmatch(stream))
                or not (index is None or (type(index) is int and index >= 0))
                or type(final) is not bool
            ):
                raise TypeError("Invalid display batch.")
            result = self.server.display_text(stream, index, text, final)
            self._send(200, {"text": result})
        except (TypeError, ValueError, RuntimeError):
            self._send(
                400, {"error": "The display hook request could not be restored."}
            )

    def do_POST(self) -> None:
        if not self._allowed():
            self._send(403, {"error": "This gateway accepts loopback clients."})
            return
        if self.path == "/veilkit/display":
            self._display()
            return
        path = (
            self.path.removesuffix("?beta=true")
            if self.server.provider == "anthropic"
            else self.path
        )
        provider = _MODEL_PATHS[self.server.provider].get(path)
        if provider is None:
            self._send(404, {"error": "Unsupported model endpoint."})
            return
        with self.server.request_lock:
            self._relay("POST", provider)

    def do_GET(self) -> None:
        if not self._allowed():
            self._send(403, {"error": "This gateway accepts loopback clients."})
        elif self.path not in {"/models", "/v1/models"}:
            self._send(404, {"error": "Unsupported model endpoint."})
        else:
            with self.server.request_lock:
                self._relay("GET", None)

    def _relay(self, method: str, provider: Provider | None) -> None:
        self._response_started = False
        try:
            room = self.server.room
            body = (
                _encoded(
                    veil_request(
                        self._read(),
                        provider,
                        room,
                        attachments=self.server.attachments,
                        recognizer=self.server.recognizer,
                    )
                )
                if provider is not None
                else None
            )
            headers = {
                key: self.headers[key] for key in _FORWARD if key in self.headers
            }
            headers["Content-Type"] = "application/json"
            headers["Accept-Encoding"] = "identity"
            with closing(self.server.connect()) as upstream:
                upstream.request(
                    method,
                    self.server.target.path.rstrip("/") + self.path,
                    body,
                    headers,
                )
                with upstream.getresponse() as response:
                    if not 200 <= response.status < 300:
                        raise ValueError("Upstream request failed.")
                    if (
                        response.getheader("Content-Encoding", "identity").lower()
                        != "identity"
                    ):
                        raise ValueError("Unsupported upstream encoding.")
                    if (
                        response.getheader("Content-Type", "").split(";")[0].strip()
                        == "text/event-stream"
                    ):
                        self._stream(response, room)
                    else:
                        raw = response.read(_LIMIT + 1)
                        if len(raw) > _LIMIT:
                            raise ValueError(
                                "Upstream response exceeded its size limit."
                            )
                        payload = _json(raw)
                        if (
                            not isinstance(payload, dict)
                            or payload.get("type") in _FAILED
                            or payload.get("status") == "failed"
                            or payload.get("error") is not None
                        ):
                            raise ValueError("Invalid upstream response.")
                        remember_response(payload, room)
                        data = _encoded(
                            restore_response(payload, room, self.server.mode)
                        )
                        self._response_started = True
                        self._send_json(200, data)
        except (
            OSError,
            http.client.HTTPException,
            ValueError,
            RuntimeError,
            TypeError,
            KeyError,
            AttributeError,
            IndexError,
        ):
            self.server.clear_room()
            self.close_connection = True
            if not self._response_started:
                self._send(
                    502, {"error": "The model request could not be completed safely."}
                )

    def _event(self, name: str, data: bytes) -> None:
        if not self._response_started:
            self._response_started = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
        prefix = f"event: {name}\n".encode() if name else b""
        self.wfile.write(prefix + b"data: " + data + b"\n\n")
        self.wfile.flush()

    def _stream(self, response, room: ConversationVeil) -> None:
        stream = ResponseStream(room, self.server.mode)
        thinking: dict[int, tuple[list[str], list[str]]] = {}
        terminal = False
        for name, raw in _events(response):
            if raw == b"[DONE]":
                for role, pending in stream.flush():
                    self._event(role, _encoded(pending))
                self._event(name, raw)
                return
            event = _json(raw)
            if (
                not isinstance(event, dict)
                or name == "error"
                or event.get("type") in _FAILED
                or event.get("error") is not None
            ):
                raise ValueError("The upstream stream failed.")
            kind = event.get("type")
            remember_response(event, room)
            if self.server.provider == "anthropic":
                if (
                    kind == "content_block_start"
                    and event.get("content_block", {}).get("type") == "thinking"
                ):
                    block = event["content_block"]
                    thinking[event["index"]] = (
                        [block.get("thinking", "")],
                        [block.get("signature", "")],
                    )
                elif kind == "content_block_delta" and event.get("index") in thinking:
                    delta = event.get("delta", {})
                    text, signature = thinking[event["index"]]
                    if delta.get("type") == "thinking_delta":
                        text.append(delta["thinking"])
                    elif delta.get("type") == "signature_delta":
                        signature.append(delta["signature"])
                elif kind == "content_block_stop":
                    parts = thinking.pop(event.get("index"), None)
                    if parts:
                        text, signature = parts
                        remember_response(
                            {
                                "type": "thinking",
                                "thinking": "".join(text),
                                "signature": "".join(signature),
                            },
                            room,
                        )
            if kind in _DONE or kind == "content_block_stop":
                for role, pending in stream.flush(event):
                    self._event(role, _encoded(pending))
            self._event(name, _encoded(stream.transform(name, event)))
            terminal |= kind in _DONE
        if not terminal:
            raise ValueError("The upstream stream ended before a terminal event.")


def _regions(value: str) -> tuple[Region, ...]:
    regions = tuple(part.strip().upper() for part in value.split(",") if part.strip())
    try:
        Policy.for_regions(*regions)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "Choose regions from KR, US, UK, EU, CA, and AU."
        ) from None
    return regions


def _packs(value: str) -> tuple[PackName, ...]:
    packs = tuple(
        dict.fromkeys(part.strip().lower() for part in value.split(",") if part.strip())
    )
    if any(pack not in PACK_NAMES for pack in packs):
        raise argparse.ArgumentTypeError(
            f"Choose packs from {', '.join(PACK_NAMES)}."
        )
    return packs  # type: ignore[return-value]


def _key_patterns(value: str) -> tuple[str, ...]:
    patterns = tuple(
        dict.fromkeys(part.strip() for part in value.split(",") if part.strip())
    )
    if not patterns:
        raise argparse.ArgumentTypeError("List at least one key pattern.")
    return patterns


def _repeat_kinds(value: str) -> tuple[str, ...]:
    if value.strip().lower() == "none":
        return ()
    try:
        kinds = tuple(
            dict.fromkeys(
                _validate_kind(part.strip().upper(), "repeat kind")
                for part in value.split(",")
                if part.strip()
            )
        )
        if "NONE" in kinds:
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError(
            "List kinds such as EMAIL,PHONE,DATE, or none."
        ) from None
    if not kinds:
        raise argparse.ArgumentTypeError("List at least one kind, or none.")
    return kinds


def _entries(path: str, name: str) -> list[tuple[int, str]]:
    """Return numbered lines other than blank lines and # comments."""
    try:
        with open(path, "rb") as file:
            text = file.read().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        raise argparse.ArgumentTypeError(
            f"Could not read the {name} file as UTF-8 text."
        ) from None
    entries = []
    for number, line in enumerate(text.split("\n"), start=1):
        line = line.rstrip("\r")
        if line.strip() and not line.strip().startswith("#"):
            entries.append((number, line))
    return entries


def _glossary(path: str) -> GlossaryMatcher:
    terms: list[str | tuple[str, str]] = []
    for number, line in _entries(path, "glossary"):
        term, tab, kind = line.partition("\t")
        term, kind = term.strip(), kind.strip()
        try:
            if not term or "\t" in kind:
                raise ValueError
            terms.append((term, _validate_kind(kind)) if tab else term)
        except ValueError:
            # Name the line, never its content.
            raise argparse.ArgumentTypeError(
                f"Glossary line {number} must be a term, optionally followed by "
                "a tab and an uppercase kind such as PROJECT."
            ) from None
    if not terms:
        raise argparse.ArgumentTypeError("The glossary file has no terms.")
    return GlossaryMatcher(terms)


def _allowlist(path: str) -> Allowlist | None:
    terms = [line.strip() for _, line in _entries(path, "allowlist")]
    return Allowlist(terms) if terms else None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=tuple(_MODEL_PATHS), required=True)
    parser.add_argument("--upstream", required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--mode",
        choices=_MODES,
        help="Restore mode: display (Anthropic default), tools (OpenAI default), "
        "full, or none.",
    )
    parser.add_argument(
        "--attachments", choices=("omit", "reject", "mask"), default="omit"
    )
    parser.add_argument("--ocr-languages", default="eng")
    parser.add_argument(
        "--regions",
        type=_regions,
        default=(),
        help="Comma-separated regions to add to the universal rules, such as KR,US.",
    )
    parser.add_argument(
        "--packs",
        type=_packs,
        default=(),
        help=f"Comma-separated non-PII packs: {', '.join(PACK_NAMES)}.",
    )
    parser.add_argument(
        "--glossary",
        type=_glossary,
        metavar="PATH",
        help="UTF-8 file with one term per line, or a term, a tab and a kind.",
    )
    parser.add_argument(
        "--allow",
        type=_allowlist,
        metavar="PATH",
        help="UTF-8 file with one value per line that is never masked.",
    )
    parser.add_argument("--token-mode", choices=("key", "semantic"), default="key")
    parser.add_argument(
        "--numeric-args",
        choices=("reject", "preserve_type"),
        default="reject",
        help="How to handle sensitive numbers in tool-call data.",
    )
    parser.add_argument(
        "--numeric-keys",
        type=_key_patterns,
        default=(),
        metavar="GLOB,GLOB",
        help="Tool-data keys whose numbers are always replaced, such as amount,*_id.",
    )
    parser.add_argument(
        "--repeat-kinds",
        type=_repeat_kinds,
        default=None,
        metavar="KIND,KIND",
        help="Kinds whose masked values are masked again wherever they reappear, "
        "or none. The default is every kind except amounts, rates, fiscal "
        "periods, business metrics, dates and bare numbers.",
    )
    return parser


def _settings(argv: Sequence[str] | None = None) -> tuple[argparse.Namespace, Policy]:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.mode == "display" and args.provider != "anthropic":
        parser.error("--mode display needs --provider anthropic.")
    if args.numeric_keys and args.numeric_args != "preserve_type":
        parser.error("--numeric-keys needs --numeric-args preserve_type.")
    if args.numeric_args == "preserve_type" and args.mode == "none":
        parser.error("--numeric-args preserve_type needs a mode that restores tools.")
    policy = replace(
        Policy.for_regions(*args.regions),
        packs=args.packs,
        detectors=(args.glossary,) if args.glossary is not None else (),
        allowlist=args.allow,
    )
    return args, policy


def main(argv: Sequence[str] | None = None) -> None:
    args, policy = _settings(argv)
    with Gateway(
        args.port,
        provider=args.provider,
        upstream=args.upstream,
        mode=args.mode,
        display_token=os.environ.get(_DISPLAY_ENV),
        attachments=args.attachments,
        recognizer=(
            Tesseract(languages=args.ocr_languages)
            if args.attachments == "mask"
            else None
        ),
        policy=policy,
        token_mode=args.token_mode,
        numeric_mode=args.numeric_args,
        numeric_keys=args.numeric_keys,
        repeat_kinds=args.repeat_kinds,
    ) as gateway:
        print(f"VeilKit listening on 127.0.0.1:{gateway.server_port}.")
        try:
            gateway.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
