"""Run the whole app on your laptop with no AWS account: in-memory store, demo data, rule-based agent.

    python scripts/local_server.py          -> http://localhost:8000
    LLM_PROVIDER=bedrock python scripts/local_server.py   (uses your AWS credentials for Bedrock)
"""
from __future__ import annotations

import json
import logging
import mimetypes
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from wsh.api import handler, load_locations  # noqa: E402
from wsh.llm import make_llm  # noqa: E402
from wsh.metrics import TimedStore  # noqa: E402
from wsh.seed import seed  # noqa: E402
from wsh.service import HandoverService  # noqa: E402
from wsh.store import InMemoryStore  # noqa: E402

FRONTEND = ROOT / "frontend"
logging.basicConfig(level=logging.WARNING, format="%(message)s")  # shows the per-request timing lines
SERVICE = HandoverService(TimedStore(InMemoryStore()), load_locations(), make_llm())
seed(SERVICE.store)


class Handler(BaseHTTPRequestHandler):
    def _api(self, method: str) -> None:
        url = urlparse(self.path)
        length = int(self.headers.get("content-length") or 0)
        event = {
            "requestContext": {"http": {"method": method}},
            "rawPath": url.path[len("/api"):] or "/",
            "queryStringParameters": {k: v[0] for k, v in parse_qs(url.query).items()} or None,
            "body": self.rfile.read(length).decode("utf-8") if length else None,
        }
        out = handler(event, service=SERVICE)
        body = out["body"].encode("utf-8")
        self.send_response(out["statusCode"])
        for k, v in out["headers"].items():
            self.send_header(k, v)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/api/"):
            return self._api("GET")
        rel = urlparse(self.path).path.lstrip("/") or "index.html"
        f = (FRONTEND / rel).resolve()
        if FRONTEND.resolve() not in f.parents or not f.is_file():
            self.send_error(404)
            return
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("content-type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):  # noqa: N802
        if self.path.startswith("/api/"):
            return self._api("POST")
        self.send_error(404)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s\n" % (fmt % args))


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    print(f"Winter Shift Handover on http://localhost:{port}  (agent: {SERVICE.llm.name})")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
