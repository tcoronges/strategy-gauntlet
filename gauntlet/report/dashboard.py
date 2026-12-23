"""The dashboard: three static files and one JSON endpoint, on a private address.

Data is collected on request and never cached for long, and the page itself turns red when the data
it holds gets old, so a dead machine cannot look healthy.

    python -m gauntlet.report.dashboard
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from gauntlet.config import settings
from gauntlet.report import summary, weekly
from gauntlet.report.status import beat

PAGE = Path(__file__).parent / "page"
FILES = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
}
CACHE_SECONDS = 20


class Cache:
    """One collection at a time, reused for a few seconds, so many viewers cost no more than one."""

    def __init__(self):
        self.lock, self.made, self.body = threading.Lock(), -CACHE_SECONDS, b""

    def get(self) -> bytes:
        with self.lock:
            if time.monotonic() - self.made > CACHE_SECONDS:
                self.body = json.dumps({**summary.collect(), "report": weekly.latest()}).encode()
                self.made = time.monotonic()
            return self.body


class Handler(BaseHTTPRequestHandler):
    cache = Cache()

    def do_GET(self) -> None:
        if self.path == "/data.json":
            try:
                self.reply(200, "application/json", self.cache.get())
            except Exception as e:
                self.reply(500, "text/plain", f"{type(e).__name__}: {e}".encode())
        elif self.path in FILES:
            name, kind = FILES[self.path]
            self.reply(200, kind, (PAGE / name).read_bytes())
        else:
            self.reply(404, "text/plain", b"not found")

    def reply(self, code: int, kind: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    host = os.environ.get("GAUNTLET_DASHBOARD_HOST", settings()["dashboard"]["host"])
    server = ThreadingHTTPServer((host, settings()["dashboard"]["port"]), Handler)
    beat("dashboard", "started")  # tells the health check which version is running
    server.serve_forever()
