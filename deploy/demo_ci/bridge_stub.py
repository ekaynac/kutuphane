"""LLMDAP bridge stand-in for the demo end-to-end test (deploy/demo_ci). Standard library only.

Core calls `<LLMDAP_URL>/bridge/<route>/v1/...` with a bearer key. This server checks the key and hands the body to
`answer()` of deploy/model_stub.py (the repo's deterministic stub for chat, embeddings and rerank). Like the real bridge,
it answers HTTP 403 to a wrong key (so the preflight of demo/core/baslat.py can be tested) and to a route that the
subject `poc-kutuphane` does not have (ROUTES: the routes that spark-donanim gave it, İŞ-425, #303). It also answers
HTTP 429 to a third call at the same time (#306). A chat about TROUBLE fails once: "busy" gives 429, "cut" closes the
connection with no answer.
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model_stub  # noqa: E402  (mounted next to this file)

KEY = os.environ["STUB_KEY"]
ROUTES = {"chat-ajan", "emb", "rerank-gpu"}
LIMIT = 2             # calls at the same time, as the real bridge allows this subject
CALL_SECONDS = 0.2    # a model takes time: calls that overlap do so here too
TROUBLE = {"KÖPRÜ-YOĞUN": "busy", "KÖPRÜ-KOPUK": "cut"}   # a word in the question -> what its first chat call gets
lock = threading.Lock()
running = 0


def first_trouble(path: str, raw: bytes) -> str | None:
    if not path.endswith("/chat/completions"):
        return None
    text = json.dumps(json.loads(raw), ensure_ascii=False)
    with lock:
        word = next((w for w in TROUBLE if w in text), None)
        return TROUBLE.pop(word) if word else None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        global running
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        with lock:
            running += 1
            full = running > LIMIT
        try:
            reply = (429, {"error": "too many calls at the same time"}) if full else self.model_reply(raw)
        finally:
            with lock:  # before the answer goes out: the next call of the same caller may come at once
                running -= 1
        if reply is None:
            self.close_connection = True
            return
        status, out = reply
        data = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.send_header("x-llmdap-correlation-id-derived", (self.headers.get("x-llmdap-correlation-id") or "x") + ".d")
        self.end_headers()
        self.wfile.write(data)

    def model_reply(self, raw: bytes) -> tuple[int, dict] | None:
        """(status, answer), or None: close the connection with no answer."""
        parts = self.path.split("/", 3)  # '', 'bridge', <route>, 'v1/...'
        if self.headers.get("authorization") != f"Bearer {KEY}":
            return 403, {"error": "key refused"}
        if len(parts) < 3 or parts[2] not in ROUTES:
            return 403, {"error": "route not allowed for this subject"}
        time.sleep(CALL_SECONDS)
        try:
            trouble = first_trouble(self.path, raw)
            if trouble:
                return (429, {"error": "busy"}) if trouble == "busy" else None
            out = model_stub.answer("/" + parts[3], json.loads(raw)) if len(parts) == 4 and parts[1] == "bridge" else None
        except (ValueError, KeyError, TypeError):
            out = None
        return (200, out) if out else (400, {"error": "not found or bad request"})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8787), Handler).serve_forever()
