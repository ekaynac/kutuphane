"""demo/web/server.py against a fake Core and a fake seed-file server (see demo_fakes.py).

No database and no model: the web server is started as a subprocess and talks to the fakes over HTTP. The routes that
read the database are only checked where they refuse before a connection (no DSN yet, bad `limit`).
"""
import http.client
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from demo_fakes import FakeCore, SeedFiles, seeded_files

SERVER = Path(__file__).resolve().parents[2] / "demo" / "web" / "server.py"
PERSONAS = ("ayse", "misafir", "asistan", "kurator")
TOKENS = {p: f"tok-{p}" for p in PERSONAS}
BASE = "/poc/kutuphane/"
TTL = 0.05  # seconds that the web server keeps a seed file in these tests


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Stack:
    """A fake Core, a fake seed-file server and one web server process."""

    def __init__(self, files=None, jobs=None, **env):
        """`files`: more seed files, and `jobs`: job id -> persona of jobs that Core runs, before the server starts."""
        self.core, self.seed = FakeCore(), SeedFiles()
        self.core.valid = set(TOKENS.values())
        self.core.job_owner.update({job_id: TOKENS[persona] for job_id, persona in (jobs or {}).items()})
        self.seed.seed(TOKENS)
        self.seed.files.update(files or {})
        self.port = free_port()
        settings = {"CORE_URL": self.core.url.rstrip("/"), "CEKIRDEK_DOSYA_URL": self.seed.url, "PORT": str(self.port),
                    "DEMO_TABAN": "poc/kutuphane", "DOSYA_ONBELLEK_SN": str(TTL),
                    "ASK_PER_MINUTE": "1000", "NOTES_PER_HOUR": "1000",
                    # the asks of the shared tests stay "running": only the tests of the slots set these two
                    "MODEL_CONCURRENCY": "100", "ASK_JOBS": "100", "JOB_CHECK_SECONDS": "3600",
                    "QUEUE_SIZE": "0",  # nobody waits, so a taken slot shows as a 429 at once; the queue has its tests
                    "START_HOLD_SECONDS": "0",  # else each new web server lets no search through at its start
                    **env}
        self.proc = subprocess.Popen([sys.executable, str(SERVER)], env=settings, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 10
        while True:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                break
            except OSError:
                if time.monotonic() > deadline or self.proc.poll() is not None:
                    self.close()
                    raise RuntimeError("the web server did not start")
                time.sleep(0.05)

    def request(self, method, path, body=None, raw=None, base=BASE):
        """(status, headers, body). The path is sent as it is: no client-side normalisation."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
            conn.request(method, base + path, body=data, headers={"Content-Type": "application/json"})
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, body, **kw)

    def settle(self):
        time.sleep(TTL * 2)  # let the cached seed files expire

    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.core.stop()
        self.seed.stop()


@pytest.fixture(scope="module")
def shared():
    stack = Stack()
    yield stack
    stack.close()


@pytest.fixture
def web(shared):
    """The shared stack in the state of a finished seed, whatever an earlier test did."""
    shared.core.valid, shared.core.healthy, shared.core.feed = set(TOKENS.values()), True, True
    shared.core.log.clear()
    shared.core.calls.clear()
    changed = shared.seed.offline or shared.seed.files != seeded_files(TOKENS)
    shared.seed.offline = False
    shared.seed.files.clear()
    shared.seed.seed(TOKENS)
    if changed:
        shared.settle()  # the web server may still hold the files of the last test
    return shared


@pytest.fixture
def fresh():
    """A stack of its own, for tests that need other settings: `fresh(ASK_PER_MINUTE="2")`."""
    stacks = []

    def make(**env):
        stacks.append(Stack(**env))
        return stacks[-1]

    yield make
    for s in stacks:
        s.close()


# --- path prefix ---------------------------------------------------------------------------------------------

def test_index_is_served_under_the_prefix_only(web):
    status, headers, body = web.get("")
    assert status == 200 and b'<base href="/poc/kutuphane/">' in body
    assert "default-src 'none'" in headers["content-security-policy"]
    for outside in ("/", "/other/", "/poc/"):
        assert web.get("", base=outside)[0] == 404


def test_prefix_without_a_slash_redirects(web):
    status, headers, _ = web.get("", base="/poc/kutuphane")
    assert (status, headers["location"]) == (308, BASE)


@pytest.mark.parametrize("path", ["static/../server.py", "static/%2e%2e/server.py", "static/..%2fserver.py",
                                  "static/js/nope.js"])
def test_static_never_leaves_the_static_folder(web, path):
    assert web.get(path)[0] == 404


def test_static_files_are_served(web):
    status, headers, _ = web.get("static/js/app.js")
    assert status == 200 and headers["content-type"].startswith("text/javascript")


# --- health and seed files -----------------------------------------------------------------------------------

def test_saglik_follows_the_seed(fresh):
    web = fresh()
    web.seed.files.clear()  # nothing seeded yet: 404 on every file
    web.settle()
    assert web.get("saglik")[0] == 503
    assert web.get("api/k/ayse/v1/whoami")[0] == 503
    assert web.get("api/kayit/silmeler")[0] == 503 and web.get("api/hikaye/paket")[0] == 503
    assert web.get("api/mcp/araclar")[0] == 503
    web.seed.seed(TOKENS)  # hazir.json comes last
    web.settle()
    assert web.get("saglik")[0] == 200
    assert web.get("api/k/ayse/v1/whoami")[0] == 200


def test_saglik_needs_hazir_json_and_a_healthy_core(web):
    del web.seed.files["hazir.json"]
    web.settle()
    assert web.get("saglik")[0] == 503
    web.seed.seed(TOKENS)
    web.core.healthy = False
    web.settle()
    assert web.get("saglik")[0] == 503
    web.core.healthy = True
    assert web.get("saglik")[0] == 200


def test_file_server_down_means_not_seeded(web):
    web.seed.offline = True
    web.settle()
    assert web.get("saglik")[0] == 503
    assert web.get("api/k/ayse/v1/whoami")[0] == 503
    assert web.get("api/mcp/araclar")[0] == 503
    status, _, body = web.get("api/durum")
    assert status == 200 and json.loads(body)["ready"] is None


def test_seed_files_never_reach_the_browser(web):
    web.seed.files["vitrin_okur.dsn"] = b"postgresql://vitrin_okur@db/secret-dsn"
    web.settle()
    for name in ("ayse.jwt", "hazir.json", "vitrin_okur.dsn", "kurulum_anahtari.pub.pem"):
        for path in (name, f"static/{name}", f"static/../{name}"):
            assert web.get(path)[0] == 404
    everything = b"".join(web.get(p)[2] for p in ("api/durum", "", "api/k/ayse/v1/whoami", "api/k/ayse/v1/books"))
    assert b"secret-dsn" not in everything and not any(t.encode() in everything for t in TOKENS.values())
    for _, headers, _ in (web.get("api/k/ayse/v1/whoami"), web.get("api/durum")):
        assert "authorization" not in headers and "www-authenticate" not in headers


def test_reseed_is_picked_up_without_a_restart(fresh):
    web = fresh(DOSYA_ONBELLEK_SN="60")  # the cache would hide a new token for a minute, if it were not dropped
    assert web.get("api/k/ayse/v1/whoami")[0] == 200
    web.core.valid = {"tok-ayse-2"}  # the nightly reseed: Core has new tokens, and the file server serves them
    web.seed.files["ayse.jwt"] = b"tok-ayse-2\n"
    assert web.get("api/k/ayse/v1/whoami")[0] == 503   # Core refused the old token: not the visitor's fault
    status, _, body = web.get("api/k/ayse/v1/whoami")  # the cache was dropped, so this reads the new token
    assert status == 200 and json.loads(body)["principal"] == "user:ayse-2"


def test_new_token_is_used_after_the_cache_expires(web):
    web.core.valid.add("tok-ayse-3")
    web.seed.files["ayse.jwt"] = b"tok-ayse-3\n"
    web.settle()
    assert json.loads(web.get("api/k/ayse/v1/whoami")[2])["principal"] == "user:ayse-3"


def test_token_file_gone_is_503_not_a_core_call(web):
    del web.seed.files["misafir.jwt"]
    web.settle()
    assert web.get("api/k/misafir/v1/books")[0] == 503
    assert not [c for c in web.core.calls if c["path"].startswith("/v1/books")]


# --- proxy allow-list ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", [
    "admin", "books/x", "packages/1", "files", "health", "whoami/x", "books/ik-el-kitabi", "answers", "jobs",
    "books/../notes", "books/ik/files/..", "notes/%2e%2e/x", "jobs//result", "files/b/c/..%2fx", "files/b/c/%2e%2e/x",
    "books/ik\\files", "notes/ik/nt_abc/neighbours", "books%2ffiles", "jobs%2fjb_1", "files/b/c/a%2fb",
    "books/%252e%252e", "books%00"])
def test_disallowed_get_is_403(web, path):
    assert web.get(f"api/k/ayse/v1/{path}")[0] == 403
    assert not web.core.calls


@pytest.mark.parametrize("persona,path", [("kurator", "packages"), ("kurator", "notes/links"), ("ayse", "outcomes"),
                                          ("asistan", "citations/verify"), ("ayse", "books")])
def test_disallowed_post_is_403(web, persona, path):
    assert web.post(f"api/k/{persona}/v1/{path}", {})[0] == 403
    assert not web.core.log


def test_other_methods_and_paths(web):
    assert web.request("PUT", "api/k/ayse/v1/books", {})[0] == 405
    assert web.request("DELETE", "api/k/ayse/v1/books")[0] == 405
    assert web.get("api/k/ayse/mcp")[0] == 403          # only /v1/ is proxied
    assert web.get("api/k/root/v1/books")[0] == 404      # unknown persona
    assert web.get("api/nope")[0] == 404


def test_every_persona_reaches_core_with_its_own_token(web):
    for persona in PERSONAS:
        status, _, body = web.get(f"api/k/{persona}/v1/whoami")
        assert status == 200 and json.loads(body)["principal"] == f"user:{persona}"
    assert {c["token"] for c in web.core.calls} == set(TOKENS.values())


def test_allowed_routes_pass_the_query_through(web):
    for path in ("books", "books/ik-el-kitabi/files?limit=5", "search?q=a&k=3", "citation?handle=x", "feed",
                 "notes?book=ajan-defteri", "jobs/jb_1", "jobs/jb_1/result", "answers/a1", "files/ok/ct_1/a/b.md"):
        assert web.get(f"api/k/ayse/v1/{path}")[0] != 403, path
    assert "/v1/search?q=a&k=3" in [c["path"] for c in web.core.calls]


# One decision per request: the path is decoded once, and that value is checked, validated and forwarded.

@pytest.mark.parametrize("path", ["not%65s", "%6eotes", "n%6fte%73", "%6E%6F%74%65%73", "not%2565s"])
@pytest.mark.parametrize("persona", ["ayse", "misafir", "kurator"])
def test_encoded_notes_path_is_no_way_around_the_persona_check(web, persona, path):
    assert web.post(f"api/k/{persona}/v1/{path}", {"kind": "finding", "text": "bir not"})[0] == 403
    assert not web.core.log


def test_the_assistant_with_an_encoded_path_is_treated_like_the_plain_path(web):
    status, _, _ = web.post("api/k/asistan/v1/not%65s", {"kind": "finding", "text": "bir not"})
    assert status == 201
    assert [(e["path"], e["token"]) for e in web.core.log] == [("/v1/notes", "tok-asistan")]  # the canonical path
    assert web.post("api/k/asistan/v1/not%2565s", {"kind": "finding", "text": "x"})[0] == 403  # double encoding


def test_core_gets_the_canonical_path(web):
    assert web.get("api/k/ayse/v1/books/ik%2del-kitabi/files")[0] != 403
    assert web.get("api/k/ayse/v1/files/ok/ct_1/%C4%B1%20a.md")[0] == 200
    assert [c["path"] for c in web.core.calls] == ["/v1/books/ik-el-kitabi/files", "/v1/files/ok/ct_1/%C4%B1%20a.md"]


# --- POST bodies ---------------------------------------------------------------------------------------------

def test_ask_body_is_rebuilt_as_a_background_job(web):
    status, _, body = web.post("api/k/ayse/v1/ask", {"question": " Merhaba? ", "background": False, "k": 99,
                                                     "book": ["sirket-el-kitabi"], "idempotency_key": "x" * 10})
    assert status == 202 and json.loads(body)["job_id"].startswith("jb_")
    sent = json.loads(web.core.log[-1]["body"])
    key = sent.pop("idempotency_key")  # our own key, never the visitor's
    assert key.startswith("demo-") and key != "x" * 10
    assert sent == {"question": "Merhaba?", "background": True, "book": ["sirket-el-kitabi"]}
    assert web.core.log[-1]["token"] == "tok-ayse"


@pytest.mark.parametrize("body", [{}, {"question": ""}, {"question": "   "}, {"question": 5}, {"question": "x" * 1001},
                                  {"question": "x", "book": "not-a-list"}, {"question": "x", "book": ["../x"]},
                                  {"question": "x", "book": ["a"] * 11}])
def test_bad_ask_is_400_and_never_reaches_core(web, body):
    assert web.post("api/k/ayse/v1/ask", body)[0] == 400
    assert not web.core.log


def test_ask_that_is_not_json_is_400(web):
    assert web.post("api/k/ayse/v1/ask", raw=b"not json")[0] == 400
    assert web.post("api/k/ayse/v1/ask", raw=b"[1]")[0] == 400


def test_notes_are_for_the_assistant_only(web):
    note = {"kind": "finding", "text": "bir not"}
    for persona in ("ayse", "misafir", "kurator"):
        assert web.post(f"api/k/{persona}/v1/notes", note)[0] == 403
    assert not web.core.log
    assert web.post("api/k/asistan/v1/notes", note)[0] == 201
    assert web.core.log[-1]["token"] == "tok-asistan"


def test_note_body_is_rebuilt_into_the_journal(web):
    web.post("api/k/asistan/v1/notes", {"kind": "lesson", "text": " metin ", "origin": "human", "book": "baska-defter",
                                        "citations": ["x"], "idempotency_key": "k" * 10})
    assert json.loads(web.core.log[-1]["body"]) == {"book": "ajan-defteri", "kind": "lesson", "text": "metin",
                                                    "origin": "human"}


@pytest.mark.parametrize("body", [{"kind": "nope", "text": "a"}, {"kind": "finding"}, {"kind": "finding", "text": ""},
                                  {"kind": "finding", "text": "x" * 2001}, {"kind": "finding", "text": "a", "origin": "root"}])
def test_bad_note_is_400_and_never_reaches_core(web, body):
    assert web.post("api/k/asistan/v1/notes", body)[0] == 400
    assert not web.core.log


def test_cancel_sends_no_body(web):
    assert web.post("api/k/ayse/v1/jobs/jb_1/cancel", {"evil": 1})[0] == 200
    assert web.core.log[-1]["body"] == ""


# --- limits --------------------------------------------------------------------------------------------------

def test_large_bodies_are_refused(web):
    assert web.post("api/k/ayse/v1/ask", raw=b"x" * 20000)[0] == 413
    assert web.post("api/k/asistan/v1/notes", raw=b"x" * 20000)[0] == 413
    assert not web.core.log
    assert web.get("api/k/ayse/v1/search?q=" + "a" * 5000)[0] == 403
    assert web.get("saglik")[0] == 200  # the server is still up


def test_visitors_share_a_rate_limit(fresh):
    web = fresh(ASK_PER_MINUTE="2", NOTES_PER_HOUR="2")
    assert [web.post("api/k/ayse/v1/ask", {"question": "q"})[0] for _ in range(3)] == [202, 202, 429]
    assert web.post("api/k/misafir/v1/ask", {"question": "q"})[0] == 429  # another persona, the same budget
    note = {"kind": "finding", "text": "n"}
    assert [web.post("api/k/asistan/v1/notes", note)[0] for _ in range(3)] == [201, 201, 429]
    assert len(web.core.log) == 4  # a refused request never reached Core


def test_search_and_ask_share_the_model_budget(fresh):
    web = fresh(ASK_PER_MINUTE="3")
    assert web.get("api/k/ayse/v1/search?q=a")[0] == 200
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202
    assert web.get("api/k/misafir/v1/search?q=b")[0] == 200   # another persona, the same budget
    assert web.get("api/k/ayse/v1/search?q=c")[0] == 429
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 429
    assert [c["path"] for c in web.core.calls] == ["/v1/search?q=a", "/v1/search?q=b"]  # nothing past the budget
    assert len(web.core.log) == 1
    for path in ("books", "citation?handle=x", "notes", "feed", "whoami", "files/ok/ct_1/a.md"):  # these stay free
        assert web.get(f"api/k/ayse/v1/{path}")[0] != 429


def test_a_refused_ask_does_not_use_the_budget(fresh):
    web = fresh(ASK_PER_MINUTE="1")
    assert web.post("api/k/ayse/v1/ask", {"question": ""})[0] == 400
    assert web.post("api/k/ayse/v1/ask", raw=b"nope")[0] == 400
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202


def guest_asks(web) -> int:
    """The status of an ask of the guest: 202, or 429 when the ask slots are taken."""
    return web.post("api/k/misafir/v1/ask", {"question": "g"})[0]


def together(calls: list, gap: float = 0.0) -> list:
    """The results of the calls, which start one after the other with `gap` seconds between them."""
    out = [None] * len(calls)

    def run(i):
        out[i] = calls[i]()
    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for t in threads:
        t.start()
        time.sleep(gap)
    for t in threads:
        t.join()
    return out


def sira(web) -> dict:
    return json.loads(web.get("api/sira")[2])


def test_calls_wait_for_their_turn_in_order(fresh):  # #306
    web = fresh(MODEL_CONCURRENCY="1", QUEUE_SIZE="8")
    web.core.search_delay = 0.2
    note = {"kind": "finding", "text": "n"}
    got = together([lambda: web.get("api/k/ayse/v1/search?q=1"), lambda: web.get("api/k/misafir/v1/search?q=2"),
                    lambda: web.post("api/k/asistan/v1/notes", note), lambda: web.get("api/k/ayse/v1/search?q=3"),
                    lambda: sira(web)], gap=0.03)
    assert [r[0] for r in got[:4]] == [200, 200, 201, 200]
    assert web.core.most_at_once == 1  # a note uses the model too
    assert [c["path"][-1] for c in web.core.calls] == ["1", "2", "3"]
    assert got[4] == {"running": 1, "waiting": 3} and sira(web) == {"running": 0, "waiting": 0}


def test_a_full_queue_and_a_long_wait_give_429_with_retry_after(fresh):
    web = fresh(MODEL_CONCURRENCY="1", QUEUE_SIZE="1", QUEUE_SECONDS="0.3")
    web.core.search_delay = 0.9
    started = time.monotonic()
    took = {}

    def search(q):
        status, headers, _ = web.get(f"api/k/ayse/v1/search?q={q}")
        took[q] = time.monotonic() - started
        return status, headers.get("retry-after")
    assert together([lambda: search("runs"), lambda: search("waits"), lambda: search("full")], gap=0.05) == [
        (200, None), (429, "5"), (429, "5")]
    assert took["full"] < 0.25 < took["waits"] < 0.8  # the first at once, the second after its wait
    assert len(web.core.calls) == 1 and sira(web) == {"running": 0, "waiting": 0}


def test_an_ask_waits_for_an_open_job_and_makes_one_job(fresh):
    web = fresh(ASK_JOBS="1", QUEUE_SIZE="8", JOB_CHECK_SECONDS="0.1")
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202

    def end_the_first_job():
        time.sleep(0.4)
        assert [e["path"] for e in web.core.log] == ["/v1/ask"] and sira(web)["waiting"] == 1
        web.core.job_state = "succeeded"
        return True
    assert together([lambda: guest_asks(web), end_the_first_job]) == [202, True]
    assert [e["path"] for e in web.core.log] == ["/v1/ask"] * 2 and len(web.core.job_owner) == 2


def test_a_running_ask_does_not_hold_up_a_search(fresh):  # Core runs 1 job, and 1 more call fits the bridge
    web = fresh(ASK_JOBS="1", MODEL_CONCURRENCY="1")
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202
    assert web.get("api/k/misafir/v1/search?q=a")[0] == 200 and guest_asks(web) == 429
    assert sira(web) == {"running": 1, "waiting": 0}


def test_only_a_few_model_calls_run_at_once(fresh):
    web = fresh(MODEL_CONCURRENCY="1")
    web.core.search_delay = 0.6
    slow = {}
    thread = threading.Thread(target=lambda: slow.update(status=web.get("api/k/ayse/v1/search?q=slow")[0]))
    thread.start()
    time.sleep(0.25)
    assert web.get("api/k/misafir/v1/search?q=second")[0] == 429
    assert web.get("api/k/ayse/v1/books")[0] == 200  # other routes are not held up
    thread.join()
    assert slow["status"] == 200
    assert web.get("api/k/ayse/v1/search?q=after")[0] == 200  # the slot is free again


def test_a_slow_search_or_note_gets_its_answer_while_core_works(fresh):  # an error only when Core has stopped to try
    web = fresh(MODEL_CONCURRENCY="1", CORE_TIMEOUT="0.3")
    web.core.search_delay = 0.8
    assert web.get("api/k/ayse/v1/search?q=slow")[0] == 200
    assert web.post("api/k/asistan/v1/notes", {"kind": "lesson", "text": "t"})[0] == 201


def test_a_lost_call_keeps_its_place_as_long_as_core_can_work_on_it(fresh):
    web = fresh(MODEL_CONCURRENCY="1", MODEL_CALL_SECONDS="1", QUEUE_SIZE="8")
    web.core.search_drops, web.core.search_delay = 1, 0.9  # the connection breaks, and the model works on
    lost_at = time.monotonic()
    assert web.get("api/k/ayse/v1/search?q=lost")[0] == 502
    assert sira(web) == {"running": 1, "waiting": 0}
    assert web.get("api/k/ayse/v1/search?q=after")[0] == 200  # it waited for the place
    assert time.monotonic() - lost_at >= 1.8 and web.core.most_at_once == 1  # never both at the model
    web.core.search_delay = 1.3  # no reply in time: the place stays taken from then on, and comes back once
    assert web.get("api/k/ayse/v1/search?q=too-slow")[0] == 502 and sira(web)["running"] == 1
    time.sleep(1.1)
    assert sira(web) == {"running": 0, "waiting": 0}


def test_a_new_server_lets_no_search_through_as_long_as_an_old_one_can_run(fresh):  # the last server may have left one
    started = time.monotonic()  # the queue time is shorter than the hold: the searches wait for both, with no error
    web = fresh(MODEL_CONCURRENCY="1", MODEL_CALL_SECONDS="2", START_HOLD_SECONDS="2", QUEUE_SIZE="8", QUEUE_SECONDS="0.5")
    assert sira(web) == {"running": 1, "waiting": 0}

    def ask_while_searches_wait():
        assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202 and time.monotonic() - started < 1.8
        return web.core.calls == []
    assert together([lambda: web.get("api/k/ayse/v1/search?q=a")[0], lambda: web.get("api/k/ayse/v1/search?q=b")[0],
                     ask_while_searches_wait], gap=0.05) == [200, 200, True]
    assert time.monotonic() - started >= 2 and web.core.most_at_once == 1


def test_the_start_hold_is_the_longest_time_of_a_search():
    env = {k: v for k, v in os.environ.items() if k not in ("START_HOLD_SECONDS", "MODEL_CALL_SECONDS")}
    code = "import server; print(server.START_HOLD_SECONDS == server.MODEL_CALL_SECONDS >= 2 * 120)"
    run = subprocess.run([sys.executable, "-B", "-c", code], cwd=SERVER.parent, env=env, capture_output=True, text=True)
    assert run.stdout.strip() == "True", run.stderr


def test_a_core_that_is_down_holds_no_place(fresh):  # no connection, so Core has no call
    web = fresh(MODEL_CONCURRENCY="1", CORE_URL="http://127.0.0.1:9")
    assert web.get("api/k/ayse/v1/search?q=a")[0] == 502 and sira(web)["running"] == 0


def test_a_running_ask_job_keeps_its_slot_until_it_ends(fresh):
    web = fresh(ASK_JOBS="1", JOB_CHECK_SECONDS="0.1")
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202
    assert guest_asks(web) == 429  # the model still works on the job after the 202
    web.core.job_state = "succeeded"
    time.sleep(0.3)  # the check thread sees the end of the job
    assert guest_asks(web) == 202


def test_a_refused_model_call_does_not_call_core(fresh):
    web = fresh(ASK_JOBS="1")
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202
    assert [guest_asks(web) for _ in range(5)] == [429] * 5
    assert web.core.calls == [] and len(web.core.log) == 1  # no job check: only the check thread asks Core


def test_a_poll_by_the_asker_frees_the_slot_and_a_poll_by_another_does_not(fresh):
    web = fresh(ASK_JOBS="1")
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202
    assert web.get("api/k/misafir/v1/jobs/jb_1")[0] == 404  # Core hides the job from another persona
    assert guest_asks(web) == 429
    web.core.job_state = "failed"
    assert web.get("api/k/ayse/v1/jobs/jb_1")[0] == 200
    web.core.job_state = "running"  # only the poll above can have freed the slot
    assert guest_asks(web) == 202


def test_a_job_that_runs_too_long_is_cancelled_and_keeps_its_slot_until_it_stops(fresh):
    web = fresh(ASK_JOBS="1", JOB_CANCEL_SECONDS="0.3", JOB_CHECK_SECONDS="0.1")
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202
    time.sleep(0.6)  # no traffic at all: the check thread cancels the job
    assert [e["path"] for e in web.core.log] == ["/v1/ask", "/v1/jobs/jb_1/cancel"]  # one cancel is enough
    assert guest_asks(web) == 429  # Core still runs the job after the cancel
    web.core.job_state = "cancelled"
    time.sleep(0.3)
    assert guest_asks(web) == 202


def test_a_cancel_that_fails_is_sent_again(fresh):
    web = fresh(ASK_JOBS="1", JOB_CANCEL_SECONDS="0.3", JOB_CHECK_SECONDS="0.1")
    web.core.cancel_errors = 1
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202
    time.sleep(0.8)  # the first cancel gets a 503, the next round sends it again, and Core answers
    assert [e["path"] for e in web.core.log] == ["/v1/ask"] + ["/v1/jobs/jb_1/cancel"] * 2  # no third cancel
    assert guest_asks(web) == 429  # Core still runs the job
    web.core.job_state = "cancelled"
    time.sleep(0.3)
    assert guest_asks(web) == 202


# --- a restarted web server -----------------------------------------------------------------------------------

JOB_A, JOB_B = "jb_" + "a" * 32, "jb_" + "b" * 32


def open_job(conn, job_id: str, principal: str, on_behalf_of: str | None = None) -> None:
    conn.execute("INSERT INTO ask_job (id, principal, on_behalf_of, correlation_id, question, scope, status) "
                 "VALUES (%s, %s, %s, 'c', 'q', '{}', 'running')", (job_id, principal, on_behalf_of))


def test_an_ask_waits_until_the_open_jobs_are_read(fresh):
    web = fresh(files={"vitrin_okur.dsn": b"postgresql://vitrin_okur@127.0.0.1:1/kutuphane\n"},
                JOB_CHECK_SECONDS="0.1")  # a seeded DSN, but no database answers
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 503 and web.core.log == []
    assert web.get("api/k/ayse/v1/books")[0] == 200 == web.get("api/k/ayse/v1/search?q=a")[0]  # only an ask waits
    del web.seed.files["vitrin_okur.dsn"]  # Core reseeds: the database is new, so no job of the last server runs
    time.sleep(1.0)
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202


def test_a_restarted_web_server_holds_the_running_jobs_of_the_last_one(conn, fresh):
    open_job(conn, JOB_A, "user:ayse.yilmaz")
    web = fresh(files={"vitrin_okur.dsn": os.environ["KUTUPHANE_TEST_DSN"].encode()}, jobs={JOB_A: "ayse"},
                ASK_JOBS="1", JOB_CHECK_SECONDS="0.1")
    assert guest_asks(web) == 429  # Core still runs the job of the last web server
    web.core.job_state = "succeeded"
    time.sleep(0.4)
    assert guest_asks(web) == 202


def test_open_jobs_beyond_the_slots_wait_for_a_slot(conn, fresh):
    open_job(conn, JOB_A, "user:ayse.yilmaz")
    open_job(conn, JOB_B, "agent:demo-asistan", "user:ayse.yilmaz")  # the assistant works on behalf of Ayşe
    web = fresh(files={"vitrin_okur.dsn": os.environ["KUTUPHANE_TEST_DSN"].encode()},
                jobs={JOB_A: "ayse", JOB_B: "asistan"}, ASK_JOBS="1", JOB_CHECK_SECONDS="0.1")
    del web.core.job_owner[JOB_A]  # Core: the first job is gone
    time.sleep(0.4)
    assert guest_asks(web) == 429  # the second job took its slot
    del web.core.job_owner[JOB_B]
    time.sleep(0.4)
    assert guest_asks(web) == 202


def test_a_job_keeps_its_slot_while_the_tokens_cannot_be_read(fresh):
    web = fresh(ASK_JOBS="1", JOB_CHECK_SECONDS="0.1")
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 202
    web.seed.offline = True
    time.sleep(0.4)  # the check thread cannot ask Core: no token
    assert guest_asks(web) == 429  # not 503: the slot is still taken
    web.seed.offline = False
    web.core.job_state = "succeeded"
    time.sleep(0.4)
    assert guest_asks(web) == 202


# Core makes the job, and then the web server cannot learn it from the reply
UNCLEAR_REPLIES = {"500": (500, {"error": "upstream"}), "503": (503, {"error": "upstream"}),
                   "202 broken JSON": (202, b"{not json"), "202 no job id": (202, {"status": "queued"})}


@pytest.mark.parametrize("lose", ["drop", *UNCLEAR_REPLIES])
def test_a_lost_ask_reply_keeps_the_slot_and_the_job_is_found_and_cancelled(fresh, lose):
    web = fresh(ASK_JOBS="1", JOB_CHECK_SECONDS="0.1")
    if lose == "drop":
        web.core.ask_drops = 1  # the connection closes with no reply
    else:
        web.core.ask_bad_reply = UNCLEAR_REPLIES[lose]
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == (502 if lose == "drop" else UNCLEAR_REPLIES[lose][0])
    assert guest_asks(web) == 429  # Core may run the job
    time.sleep(0.5)
    asks = [json.loads(e["body"])["idempotency_key"] for e in web.core.log if e["path"] == "/v1/ask"]
    assert len(asks) == 2 and asks[0] == asks[1]  # sent again with the same key: Core gives the same job
    assert web.core.log[-1]["path"] == "/v1/jobs/jb_1/cancel"  # nobody waits for its answer
    assert guest_asks(web) == 429  # Core still runs it after the cancel
    web.core.job_state = "cancelled"
    time.sleep(0.3)
    assert guest_asks(web) == 202


def test_a_lost_ask_whose_job_exists_keeps_its_slot_through_401_and_the_job_limit(fresh):
    web = fresh(ASK_JOBS="1", JOB_CHECK_SECONDS="0.1")
    web.core.ask_drops = 1  # Core makes the job, and its reply is lost
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 502
    web.core.ask_unauthorized = True  # the retry is refused for its token: no proof about the job
    time.sleep(0.4)
    assert guest_asks(web) == 429
    web.core.ask_unauthorized, web.core.ask_limit = False, True
    time.sleep(0.4)  # at the job limit Core still gives the job of a known key; the check thread cancels it
    assert web.core.log[-1]["path"] == "/v1/jobs/jb_1/cancel"
    assert guest_asks(web) == 429  # the job still runs
    web.core.job_state, web.core.ask_limit = "cancelled", False
    time.sleep(0.3)
    assert guest_asks(web) == 202


def test_a_lost_ask_with_no_job_frees_its_slot_when_core_proves_it(fresh):
    web = fresh(ASK_JOBS="1", JOB_CHECK_SECONDS="0.1")
    web.core.ask_drops_early, web.core.ask_limit = 1, True  # the connection closes before Core makes a job
    assert web.post("api/k/ayse/v1/ask", {"question": "q"})[0] == 502
    time.sleep(0.4)  # the retry gets 429: Core looked the key up first and found no job
    assert web.core.job_owner == {}  # Core never made a job
    web.core.ask_limit = False
    assert guest_asks(web) == 202


def test_a_job_keeps_its_slot_when_the_visitor_hangs_up(fresh):
    web = fresh(ASK_JOBS="1")
    web.core.ask_delay = 0.3
    body = json.dumps({"question": "q"}).encode()
    s = socket.create_connection(("127.0.0.1", web.port))
    s.sendall(f"POST {BASE}api/k/ayse/v1/ask HTTP/1.1\r\nHost: 127.0.0.1:{web.port}\r\n"
              f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
    time.sleep(0.1)  # the web server reads the request and waits for Core
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    s.close()  # a reset: the 202 of Core cannot reach the visitor
    time.sleep(0.5)
    assert [e["path"] for e in web.core.log] == ["/v1/ask"]  # Core took the job, and the model works on it
    assert guest_asks(web) == 429


def test_two_asks_keep_two_slots(fresh):
    web = fresh(ASK_JOBS="2")
    assert [web.post("api/k/ayse/v1/ask", {"question": "q"})[0] for _ in range(2)] == [202, 202]  # jb_1 and jb_2
    assert guest_asks(web) == 429


# --- what Core sends back ------------------------------------------------------------------------------------

def test_a_file_is_shown_as_text_and_sandboxed(web):
    status, headers, body = web.get("api/k/ayse/v1/files/ok/ct_1/a.md")
    assert status == 200 and headers["content-type"].startswith("text/plain")
    assert headers["content-security-policy"] == "sandbox" and headers["x-content-type-options"] == "nosniff"
    assert b"<script>" in body  # untouched; it is only never rendered


def test_a_file_error_keeps_its_status_and_json(web):
    status, headers, body = web.get("api/k/ayse/v1/files/gone/ct_1/a.md")
    assert status == 404 and "application/json" in headers["content-type"] and b"erased" in body


def test_feed_is_passed_through_with_its_type(web):
    status, headers, body = web.get("api/k/ayse/v1/feed")
    assert status == 200 and headers["content-type"].startswith("application/atom+xml") and b"<feed" in body
    web.core.feed = False  # v1.1.1 has no feed: the 404 must reach the page as it is
    assert web.get("api/k/ayse/v1/feed")[0] == 404


def test_core_down_is_502(fresh):
    web = fresh()
    web.core.stop()
    assert web.get("api/k/ayse/v1/books")[0] == 502


def test_mcp_tools_survive_the_host_check(web):
    status, _, body = web.get("api/mcp/araclar")  # the fake wants Core's public host: the server learns it on a 421
    assert status == 200 and json.loads(body)["tools"][0]["name"] == "search_library"
    assert web.core.log == [] and web.get("api/mcp/araclar")[0] == 200


# --- routes with their own checks ----------------------------------------------------------------------------

@pytest.mark.parametrize("limit", ["abc", "0", "201", "-1"])
def test_model_call_limit_is_checked(web, limit):
    assert web.get(f"api/kayit/model-calls?limit={limit}")[0] == 400


def test_database_routes_say_503_without_a_dsn(web):
    for path in ("api/kayit/model-calls?limit=5", "api/kayit/silmeler", "api/hikaye/paket"):
        assert web.get(path)[0] == 503
    assert web.get("api/hikaye/paket?id=x")[0] == 400


def test_durum_shows_the_seed_and_core(web):
    status, _, body = web.get("api/durum")
    data = json.loads(body)
    assert status == 200 and data["core"]["ok"] is True and data["ready"]["core_version"] == "v1.1.1"
