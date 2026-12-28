"""Fakes for the tests of demo/web/server.py: a fake Core (API) and a fake seed-file server. Both run in-process on a
free port. The web server under test runs as a subprocess and sees them only over HTTP."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Kütüphane haberleri</title><updated>2026-12-25T10:00:00Z</updated>
<entry><title>Yeni sürüm</title><id>urn:1</id><updated>2026-12-25T09:00:00Z</updated><summary>Bir kitap değişti.</summary></entry>
</feed>"""
PUBLIC_HOST = "kutuphane.example"  # the host that the fake Core wants on /mcp, as KUTUPHANE_PUBLIC_URL does


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, handler):
        super().__init__(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/"

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


class FakeCore:
    """Answers like Core where the web server needs it. `valid` is the set of tokens that Core accepts."""

    def __init__(self):
        self.log: list[dict] = []   # every POST: path, body, token
        self.calls: list[dict] = []  # every authenticated GET: path, token
        self.valid: set[str] = set()
        self.healthy = True
        self.feed = True
        self.search_delay = 0.0  # seconds that GET /v1/search and POST /v1/notes take, to hold a slot of the web server
        self.search_drops = 0  # the next searches whose connection closes while the model works on them
        self.at_once = self.most_at_once = 0  # searches and notes at the same time: now, and the most so far
        self.counting = threading.Lock()
        self.job_state = "running"  # the status of every ask job
        self.ask_delay = 0.0  # seconds that POST /v1/ask takes
        self.cancel_errors = 0  # the next cancels that fail with a 503
        self.ask_drops = 0  # the next asks whose reply is lost: the job is made, and the connection closes
        self.ask_drops_early = 0  # the next asks whose connection closes before Core makes a job
        self.ask_unauthorized = False  # asks get 401: Core checks the token before it looks at the ask
        self.ask_limit = False  # the open-job limit: a new key gets 429; a known key still gets its job (Core order)
        self.ask_jobs: dict[str, str] = {}  # idempotency key -> job id: a retry with the key gives the same job
        self.ask_bad_reply: tuple | None = None  # (status, body): the next ask makes its job and then answers this
        self.job_owner: dict[str, str] = {}  # job id -> token of the asker; Core answers 404 to everyone else
        core = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def reply(self, code, body, ctype="application/json", headers=None):
                data = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("WWW-Authenticate", "Bearer")  # the web server must not pass this on
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def token(self):
                auth = self.headers.get("Authorization", "")
                return auth[7:] if auth.startswith("Bearer ") else None

            def use_model(self):
                with core.counting:
                    core.at_once += 1
                    core.most_at_once = max(core.most_at_once, core.at_once)
                time.sleep(core.search_delay)
                with core.counting:
                    core.at_once -= 1

            def do_GET(self):
                if self.path == "/healthz":
                    return self.reply(200 if core.healthy else 503, {"ok": core.healthy})
                if self.path == "/.well-known/oauth-protected-resource":
                    return self.reply(200, {"resource": f"https://{PUBLIC_HOST}/x"})
                token = self.token()
                if token not in core.valid:
                    return self.reply(401, {"error": "unauthenticated"})
                core.calls.append({"path": self.path, "token": token})
                if self.path.startswith("/v1/whoami"):
                    return self.reply(200, {"principal": f"user:{token[4:]}"})  # never echo the token
                if self.path.startswith("/v1/search"):
                    if core.search_drops:
                        core.search_drops -= 1
                        threading.Thread(target=self.use_model, daemon=True).start()
                        self.close_connection = True
                        return None
                    self.use_model()
                    return self.reply(200, {"results": []})
                if self.path.startswith("/v1/books"):
                    return self.reply(200, {"books": []})
                if self.path.startswith("/v1/feed"):
                    if core.feed:
                        return self.reply(200, ATOM, "application/atom+xml; charset=utf-8")
                    return self.reply(404, "Not Found", "text/plain")
                if self.path.startswith("/v1/files/ok"):
                    return self.reply(200, "<script>alert(1)</script>hello", "text/html")
                if self.path.startswith("/v1/files/"):
                    return self.reply(404, {"error": "not found: erased (er_1)"})
                if self.path.startswith("/v1/jobs/"):
                    job_id, _, rest = self.path[len("/v1/jobs/"):].partition("/")
                    if core.job_owner.get(job_id) != token:
                        return self.reply(404, {"error": "not found: job"})
                    if rest == "result":
                        ok = core.job_state == "succeeded"
                        return self.reply(200 if ok else 409, {"answer": "a"} if ok else {"error": core.job_state})
                    return self.reply(200, {"status": core.job_state})
                return self.reply(404, {"error": "not found"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                token = self.token()
                if self.path == "/mcp":
                    if self.headers.get("Host") != PUBLIC_HOST:
                        return self.reply(421, "Invalid Host header", "text/plain")
                    tool = {"name": "search_library", "description": "Search.", "inputSchema": {"type": "object"}}
                    return self.reply(200, {"jsonrpc": "2.0", "id": 2, "result": {"tools": [tool]}})
                if token not in core.valid:
                    return self.reply(401, {"error": "unauthenticated"})
                core.log.append({"path": self.path, "body": raw.decode(), "token": token})
                if self.path == "/v1/ask":  # jb_1, jb_2, ... one job per idempotency key
                    time.sleep(core.ask_delay)
                    if core.ask_unauthorized:
                        return self.reply(401, {"error": "unauthenticated"})
                    if core.ask_drops_early:
                        core.ask_drops_early -= 1
                        self.close_connection = True
                        return None
                    key = json.loads(raw or b"{}").get("idempotency_key")
                    again = key in core.ask_jobs
                    if core.ask_limit and not again:  # jobs.submit looks the key up before it counts the open jobs
                        return self.reply(429, {"error": "at most 3 open jobs per principal"})
                    job_id = core.ask_jobs[key] if again else f"jb_{len(core.job_owner) + 1}"
                    core.ask_jobs[key] = job_id
                    core.job_owner[job_id] = token
                    if core.ask_drops:
                        core.ask_drops -= 1
                        self.close_connection = True
                        return None
                    if core.ask_bad_reply:
                        (status, body), core.ask_bad_reply = core.ask_bad_reply, None
                        return self.reply(status, body)
                    return self.reply(200 if again else 202, {"job_id": job_id, "status": "queued"})
                if self.path == "/v1/notes":
                    self.use_model()
                    return self.reply(201, {"ref": "ajan-defteri@nt_x", "status": "created", "origin": "model"})
                if self.path.startswith("/v1/jobs/"):  # cancel: a running job only stops when its worker sees it
                    if core.cancel_errors:
                        core.cancel_errors -= 1
                        return self.reply(503, {"error": "busy"})
                    return self.reply(200, {"status": core.job_state})
                return self.reply(404, {"error": "not found"})

        self.server = _Server(Handler)
        self.url = self.server.url

    def stop(self):
        self.server.stop()


def seeded_files(tokens: dict[str, str], ready: dict | None = None) -> dict[str, bytes]:
    files = {f"{persona}.jwt": f"{token}\n".encode() for persona, token in tokens.items()}
    files["hazir.json"] = json.dumps(ready or {
        "seed_at": "2026-12-25T00:00:00Z", "next_reset": "2026-12-26T00:00:00Z", "core_version": "v1.1.1",
        "import_id": 1, "books": []}).encode()
    return files


class SeedFiles:
    """The file server of Core on port 8081: `files` maps a name to bytes. A missing name is 404. While `offline` is
    set, a connection is closed without an answer."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.offline = False
        seed = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if seed.offline:
                    self.close_connection = True
                    return
                data = seed.files.get(self.path.lstrip("/"))
                self.send_response(200 if data is not None else 404)
                self.send_header("Content-Length", str(len(data or b"")))
                self.end_headers()
                self.wfile.write(data or b"")

        self.server = _Server(Handler)
        self.url = self.server.url

    def seed(self, tokens: dict[str, str], ready: dict | None = None) -> None:
        """A finished seed: the four tokens and `hazir.json` last."""
        self.files.update(seeded_files(tokens, ready))

    def stop(self):
        self.server.stop()
