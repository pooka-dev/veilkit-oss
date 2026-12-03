"""Run a loopback gateway that veils Anthropic or OpenAI model requests."""

from __future__ import annotations

import argparse
import hmac
import http.client
import json
import os
import re
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from urllib.parse import urlsplit

from .llm import ConversationVeil, veil_request
from .llm._attachments import check
from .llm._requests import Attachments, Provider, remember_response
from .llm._responses import Mode, ResponseStream, restore_response
from .ocr import Recognizer, Tesseract

_LIMIT = 4 * 1024 * 1024
# Inline images and PDFs make requests larger than responses.
_REQUEST_LIMIT = 32 * 1024 * 1024
_STREAM_LIMIT = 8 * _LIMIT
_DISPLAY_ENV = "VEILKIT_DISPLAY_TOKEN"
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
    ) -> None:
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
            else ("display" if provider == "anthropic" else "none")
        )
        if mode not in ("display", "full", "none") or (
            mode == "display" and provider != "anthropic"
        ):
            raise ValueError("Invalid response mode for this provider.")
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
        self.room = ConversationVeil()
        self.request_lock = Lock()
        super().__init__(("127.0.0.1", port), _Handler)

    def clear_room(self) -> None:
        self.room.close()
        self.room = ConversationVeil()

    def server_close(self) -> None:
        self.room.close()
        super().server_close()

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
            if not isinstance(text, str):
                raise TypeError("Expected text.")
            result = self.server.room.restore(text)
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=tuple(_MODEL_PATHS), required=True)
    parser.add_argument("--upstream", required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--mode", choices=("display", "full", "none"))
    parser.add_argument(
        "--attachments", choices=("omit", "reject", "mask"), default="omit"
    )
    parser.add_argument("--ocr-languages", default="eng")
    args = parser.parse_args()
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
    ) as gateway:
        print(f"VeilKit listening on 127.0.0.1:{gateway.server_port}.")
        try:
            gateway.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
