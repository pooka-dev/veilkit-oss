"""Measure paired loopback round trips for a 32 KiB model request."""

from contextlib import ExitStack, closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps
from math import ceil
from statistics import median
from threading import Thread
from time import perf_counter

from veilkit.gateway import Gateway

_SIZE = 32 * 1024
_SAMPLE = "Case contact: gateway.benchmark@example.test. "


class Upstream(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        result = b'{"content":[]}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(result)))
        self.end_headers()
        self.wfile.write(result)

    def log_message(self, *_args):
        pass


def measure(port, body):
    start = perf_counter()
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
        connection.request("POST", "/v1/messages", body)
        with connection.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"Unexpected status {response.status}")
            response.read()
    return 1000 * (perf_counter() - start)


def run():
    empty = dumps({"messages": [{"role": "user", "content": ""}]}).encode()
    text_size = _SIZE - len(empty)
    value = (_SAMPLE * ceil(text_size / len(_SAMPLE)))[:text_size]
    body = dumps({"messages": [{"role": "user", "content": value}]}).encode()
    assert len(body) == _SIZE

    with ExitStack() as stack:
        direct = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Upstream))
        gateway = stack.enter_context(
            Gateway(
                0,
                provider="anthropic",
                upstream=f"http://127.0.0.1:{direct.server_port}",
                display_token="synthetic-display-benchmark-token",
            )
        )
        for server in (direct, gateway):
            thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            stack.callback(thread.join, timeout=2)
            stack.callback(server.shutdown)

        deltas = []
        for index in range(65):
            if index % 2:
                relay_ms = measure(gateway.server_port, body)
                direct_ms = measure(direct.server_port, body)
            else:
                direct_ms = measure(direct.server_port, body)
                relay_ms = measure(gateway.server_port, body)
            if index >= 5:
                deltas.append(relay_ms - direct_ms)

    deltas.sort()
    p95 = deltas[ceil(0.95 * len(deltas)) - 1]
    print(
        f"{_SIZE} bytes, {len(deltas)} pairs, median={median(deltas):.2f} ms, p95={p95:.2f} ms"
    )


if __name__ == "__main__":
    run()
