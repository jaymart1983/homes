"""Local test server for NavigationProxyMain.swift. It listens on 127.0.0.1 only.

Paths: /ok gives 200. /down gives 503. /bad-gateway gives 502. /frame gives a page with a frame to /down.
Each other path gives 404.
Usage: python3 navigation_server.py <port>
"""

from __future__ import annotations

import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGES = {
    "/ok": (200, "<!doctype html><title>ok</title><p>ok</p>"),
    "/down": (503, "<!doctype html><title>503</title><p>Service unavailable</p>"),
    "/bad-gateway": (502, "<!doctype html><title>502</title><p>Bad gateway</p>"),
    "/frame": (200, '<!doctype html><title>frame</title><iframe src="/down"></iframe>'),
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - the name is set by http.server.
        status, text = PAGES.get(self.path.split("?")[0], (404, "<!doctype html><title>404</title>"))
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        """Write no access log."""


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
