"""LLMDAP bridge stand-in for the demo end-to-end test (deploy/demo_ci). Standard library only.

Core calls `<LLMDAP_URL>/bridge/<route>/v1/...` with a bearer key. This server checks the key and hands the body to
`answer()` of deploy/model_stub.py (the repo's deterministic stub for chat, embeddings and rerank). Any route name works.
A wrong key gets HTTP 403, as the real bridge does, so the preflight of demo/core/baslat.py can be tested too.
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model_stub  # noqa: E402  (mounted next to this file)

KEY = os.environ["STUB_KEY"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        parts = self.path.split("/", 3)  # '', 'bridge', <route>, 'v1/...'
        if self.headers.get("authorization") != f"Bearer {KEY}":
            status, out = 403, {"error": "key refused"}
        else:
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)))
                out = model_stub.answer("/" + parts[3], body) if len(parts) == 4 and parts[1] == "bridge" else None
            except (ValueError, KeyError, TypeError):
                out = None
            status, out = (200, out) if out else (400, {"error": "not found or bad request"})
        data = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.send_header("x-llmdap-correlation-id-derived", (self.headers.get("x-llmdap-correlation-id") or "x") + ".d")
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8787), Handler).serve_forever()
