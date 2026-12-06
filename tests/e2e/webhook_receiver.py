"""Private HTTPS webhook receiver for final-image webhook E2E.

Every request is printed as one JSON line on stdout so the workflow can read
the exact delivered bytes and signature headers from the container log. The
path decides the response: ``/ok`` accepts, ``/unavailable`` asks for a retry,
and ``/redirect`` answers with a redirect that must never be followed.
"""

from __future__ import annotations

import base64
import json
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from urllib.parse import urlsplit

_MAXIMUM_REQUEST_BYTES = 16_384
_RECORDED_HEADERS = (
    "content-type",
    "user-agent",
    "webhook-id",
    "webhook-timestamp",
    "webhook-signature",
)
_lock = Lock()


class Handler(BaseHTTPRequestHandler):
    server_version = "WebhookE2EReceiver"
    sys_version = ""

    def log_message(self, format: str, *arguments: object) -> None:
        del format, arguments

    def _reply(self, status: int, headers: dict[str, str] | None = None) -> None:
        body = b"x" * 4096 if status == 200 else b""
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._reply(200 if self.path == "/e2e/status" else 404)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        if length > _MAXIMUM_REQUEST_BYTES:
            self._reply(413)
            return
        body = self.rfile.read(length)
        path = urlsplit(self.path).path
        record = {
            "path": path,
            "query": urlsplit(self.path).query,
            "headers": {name: self.headers.get(name, "") for name in _RECORDED_HEADERS},
            "body": base64.b64encode(body).decode("ascii"),
        }
        with _lock:
            print(json.dumps(record, separators=(",", ":")), flush=True)
        if path == "/ok":
            # A large 200 body proves the client discards what it does not read.
            self._reply(200)
        elif path == "/unavailable":
            self._reply(503)
        elif path == "/redirect":
            self._reply(302, {"Location": "https://hooks.e2e.test:8443/ok"})
        else:
            self._reply(404)


def main() -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain("/receiver/server.crt", "/receiver/server.key")
    server = ThreadingHTTPServer(("0.0.0.0", 8443), Handler)  # noqa: S104 - container
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
