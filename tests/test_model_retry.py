"""#306: a model call that fails for a moment is sent again a few times, inside one time limit; a refusal is final."""
import json
import socket
import ssl
import threading
import time
import types
import urllib.error
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from kutuphane import db, health, jobs, llmdap, retrieval, server, vectors
from kutuphane.gate import Actor
from test_jobs import Q, REPLY, run_ask
from test_server import U, app_env, fake, keys, verifier  # noqa: F401


class ScriptedBridge:
    """Answers each request with the next step of `steps`, and with 200 when none is left. A step is an HTTP status,
    (status, headers), "drop" (no answer), "cut" (the body stops in the middle), or an answer that does not end in
    time: "slow" (a byte of the body each 0.2 s), "stall" (some bytes, then silence), "slow headers", "slow chunks"."""

    def __init__(self):
        self.steps, self.requests, self.on_request = [], 0, None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["content-length"]))
                fake.requests += 1
                if fake.on_request:
                    fake.on_request()
                step = fake.steps.pop(0) if fake.steps else 200
                if step == "drop":
                    self.close_connection = True
                    return
                if step in ("slow headers", "slow chunks"):
                    self.close_connection = True
                    start, piece = (b"HTTP/1.1 200 OK\r\nX-Filler: ", b"a") if step == "slow headers" else \
                        (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n", b"1\r\n \r\n")
                    try:
                        self.wfile.write(start)
                        for _ in range(15):
                            self.wfile.write(piece)
                            time.sleep(0.2)
                    except OSError:
                        pass                            # the client left
                    return
                status, headers = step if isinstance(step, tuple) else (200 if isinstance(step, str) else step, {})
                body = json.dumps({"choices": [{"message": {"role": "assistant", "content": REPLY}}]}).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.close_connection = True
                if step in ("slow", "stall"):
                    try:
                        for byte in body[:4 if step == "stall" else 15]:
                            self.wfile.write(bytes([byte]))
                            time.sleep(0.2)
                        time.sleep(2 if step == "stall" else 0)
                    except OSError:
                        pass                            # the client left
                    return
                self.wfile.write(body[:10] if step == "cut" else body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def bridge(self):
        return llmdap.Bridge(f"http://127.0.0.1:{self.server.server_address[1]}", "local", "k", "local")


class Clock:
    """The clock of llmdap.py: a wait takes no real time."""

    def __init__(self):
        self.now, self.waits = 1000.0, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


@pytest.fixture
def scripted():
    s = ScriptedBridge()
    yield s
    s.server.shutdown()
    s.server.server_close()


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(llmdap, "WAIT_SECONDS", 1.0)
    monkeypatch.setattr(llmdap, "time", types.SimpleNamespace(monotonic=c.monotonic, sleep=c.sleep))
    return c


def chat(conn, bridge, **kw):
    return llmdap.chat(conn, bridge, Actor(U), model="qwen", messages=[{"role": "user", "content": "x"}],
                       source_books=[], purpose="answer", **kw)


def rows(conn):
    return conn.execute("SELECT http_status, error FROM model_call ORDER BY id").fetchall()


@pytest.mark.parametrize("step,row", [
    (429, (429, "http 429")), (502, (502, "http 502")), (503, (503, "http 503")), (504, (504, "http 504")),
    ("drop", (None, "uncertain:RemoteDisconnected")), ("cut", (200, "uncertain:IncompleteRead"))])
def test_a_failure_that_can_pass_is_sent_again(conn, scripted, clock, step, row):
    scripted.steps = [step]
    assert chat(conn, scripted.bridge())["choices"][0]["message"]["content"] == REPLY
    assert scripted.requests == 2 and rows(conn) == [row, (200, None)]
    assert conn.execute("SELECT count(DISTINCT call_id) FROM model_call").fetchone()[0] == 2  # its own record each
    assert len(clock.waits) == 1 and 0.75 <= clock.waits[0] <= 1.25


@pytest.mark.parametrize("status", [400, 401, 403, 404, 500])
def test_a_refusal_is_final(conn, scripted, clock, status):
    scripted.steps = [status]
    with pytest.raises(llmdap.EgressError, match=rf"^LLMDAP refused the call \(HTTP {status}\)$"):
        chat(conn, scripted.bridge())
    assert scripted.requests == 1 and clock.waits == []


def test_the_attempts_end_with_growing_waits(conn, scripted, clock):
    scripted.steps = [429] * 9
    with pytest.raises(llmdap.EgressError, match=r"^LLMDAP refused the call \(HTTP 429\)$"):
        chat(conn, scripted.bridge())
    assert scripted.requests == 4 and rows(conn) == [(429, "http 429")] * 4
    assert [low <= w <= high for w, (low, high) in zip(clock.waits, [(0.75, 1.25), (1.5, 2.5), (3, 5)], strict=True)
            ] == [True] * 3


@pytest.mark.parametrize("form", ["seconds", "date"])
def test_retry_after_is_followed(conn, scripted, clock, form):
    value = "20" if form == "seconds" else format_datetime(datetime.now(timezone.utc) + timedelta(seconds=20),
                                                           usegmt=True)
    scripted.steps = [(429, {"Retry-After": value})]
    chat(conn, scripted.bridge())
    assert scripted.requests == 2 and 15 <= clock.waits[0] <= 20


@pytest.mark.parametrize("value", ["0", "soon", "-5", "²"])
def test_a_retry_after_that_says_nothing_keeps_our_wait(conn, scripted, clock, value):
    scripted.steps = [(503, {"Retry-After": value.encode().decode("latin-1")})]
    chat(conn, scripted.bridge())
    assert scripted.requests == 2 and 0.75 <= clock.waits[0] <= 1.25


def test_a_wait_that_does_not_fit_ends_the_call_at_once(conn, scripted, clock):
    scripted.steps = [(429, {"Retry-After": "120"})]
    with pytest.raises(llmdap.EgressError, match="429"):
        chat(conn, scripted.bridge())
    assert scripted.requests == 1 and clock.waits == []


def test_all_attempts_share_one_time_limit(conn, scripted, clock):
    def slow():
        clock.now += 50
    scripted.steps, scripted.on_request = [504] * 9, slow
    with pytest.raises(llmdap.EgressError, match="504"):
        chat(conn, scripted.bridge())
    assert scripted.requests == 3                       # 50 + 1 + 50 + 2 s: the third attempt ends after the limit


def optional_call(conn, bridge, purpose):
    with pytest.raises(llmdap.EgressError):
        llmdap.embed(conn, llmdap.Routed(bridge, "m"), Actor(U), ["x"], source_books=[], purpose=purpose)


@pytest.mark.parametrize("purpose", ["search", "translate", "rerank", "note"])
def test_an_optional_stage_gets_one_quick_retry(conn, scripted, clock, purpose):  # the search has a result without it
    scripted.steps = [429] * 9
    optional_call(conn, scripted.bridge(), purpose)
    assert scripted.requests == 2 and clock.now - 1000 <= 1.25


def test_an_optional_stage_does_not_wait_for_a_slow_gateway(conn, scripted, clock):
    scripted.steps = [(429, {"Retry-After": "5"})]
    optional_call(conn, scripted.bridge(), "search")
    assert scripted.requests == 1 and clock.waits == []

    def slow():
        clock.now += 5
    scripted.steps, scripted.on_request = [504], slow   # the first attempt took the time already
    optional_call(conn, scripted.bridge(), "rerank")
    assert scripted.requests == 2 and clock.waits == []


def test_the_quick_retry_itself_does_not_hang(conn, scripted, monkeypatch):  # real time: a fast 429, then silence
    monkeypatch.setattr(llmdap, "OPTIONAL_RETRY_SECONDS", 0.8)
    scripted.steps = [429, "stall"]
    started = time.monotonic()
    optional_call(conn, scripted.bridge(), "search")
    assert 0.7 < time.monotonic() - started < 1.3 and scripted.requests == 2


def test_no_quick_retry_starts_after_a_late_wake_up(conn, scripted, clock, monkeypatch):
    monkeypatch.setattr(llmdap.time, "sleep", lambda seconds: clock.sleep(seconds + 10))
    scripted.steps = [429]
    optional_call(conn, scripted.bridge(), "search")
    assert scripted.requests == 1


def test_an_optional_stage_of_a_background_job_has_time(conn, scripted, clock):
    scripted.steps = [429] * 9
    with llmdap.before_retry(lambda: None):
        optional_call(conn, scripted.bridge(), "search")
    assert scripted.requests == 4


def test_our_own_timeout_is_the_last_attempt(conn, scripted, monkeypatch):
    monkeypatch.setattr(llmdap, "TIMEOUT_SECONDS", 1.0)
    release = threading.Event()
    scripted.on_request = lambda: release.wait(5)
    try:
        with pytest.raises(llmdap.EgressError, match="unreachable or invalid answer"):
            chat(conn, scripted.bridge())
    finally:
        release.set()
    assert scripted.requests == 1


@pytest.mark.parametrize("step,status", [("slow", 200), ("stall", 200), ("slow chunks", 200), ("slow headers", None)])
def test_an_answer_that_comes_slowly_does_not_pass_the_limit(conn, scripted, monkeypatch, step, status):
    monkeypatch.setattr(llmdap, "TIMEOUT_SECONDS", 1.0)
    scripted.steps = [step]                             # no single read of the socket runs into a timeout
    started = time.monotonic()
    with pytest.raises(llmdap.EgressError, match="unreachable or invalid answer: TimeoutError"):
        chat(conn, scripted.bridge())
    assert time.monotonic() - started < 1.5 and scripted.requests == 1
    assert rows(conn) == [(status, "uncertain:TimeoutError")]
    time.sleep(0.3)                                     # the bridge still sends for 2 s: the connection was closed
    assert not [t for t in threading.enumerate() if t.name == "model-call"]


def test_a_connection_that_opens_after_the_limit_is_closed(conn, scripted, monkeypatch):
    monkeypatch.setattr(llmdap, "TIMEOUT_SECONDS", 0.3)
    real = socket.create_connection

    def slow_connect(*args, **kw):
        time.sleep(0.6)
        return real(*args, **kw)
    monkeypatch.setattr(socket, "create_connection", slow_connect)
    with pytest.raises(llmdap.EgressError, match="TimeoutError"):
        chat(conn, scripted.bridge())
    time.sleep(0.6)
    assert scripted.requests == 0 and not [t for t in threading.enumerate() if t.name == "model-call"]


def test_a_tls_handshake_does_not_pass_the_limit(conn, monkeypatch):
    monkeypatch.setattr(llmdap, "TIMEOUT_SECONDS", 1.0)
    real = socket.create_connection

    def slow_connect(*args, **kw):                      # the handshake starts at 0.6 s and has its own 1 s
        time.sleep(0.6)
        return real(*args, **kw)
    monkeypatch.setattr(socket, "create_connection", slow_connect)
    with socket.create_server(("127.0.0.1", 0)) as silent:  # it accepts the connection and never answers
        started = time.monotonic()
        with pytest.raises(llmdap.EgressError, match="TimeoutError"):
            chat(conn, llmdap.Bridge(f"https://127.0.0.1:{silent.getsockname()[1]}", "local", "k", "local"))
        assert time.monotonic() - started < 1.3
        time.sleep(0.2)
        assert not [t for t in threading.enumerate() if t.name == "model-call"]


def test_nothing_is_sent_when_the_time_is_over(conn, scripted, clock, monkeypatch):
    def slow_check(*args):
        clock.now += 200
    monkeypatch.setattr(llmdap, "_check_egress", slow_check)
    with pytest.raises(llmdap.EgressError, match="TimeoutError"):
        chat(conn, scripted.bridge())
    assert scripted.requests == 0


@pytest.mark.parametrize("steps,requests,waits", [
    ([401], 1, []), ([429], 2, [5.0]), ([(429, {"Retry-After": "30"})], 2, [30.0]), ([503] * 9, 3, [5.0, 10.0]),
    ([(429, {"Retry-After": "3600"})], 1, [])])
def test_indexing_follows_the_same_rules(conn, scripted, monkeypatch, steps, requests, waits):
    slept = []
    monkeypatch.setattr(vectors, "time", types.SimpleNamespace(sleep=slept.append))
    monkeypatch.setattr(vectors, "embedded_text", lambda text: text)
    scripted.steps = list(steps)
    with pytest.raises(llmdap.EgressError) as err:      # the stub gives no embeddings: a 200 fails too, and is final
        vectors._embed(conn, llmdap.Routed(scripted.bridge(), "m"), Actor(U), "kitap", [(0, 0, 0, 0, 0, "x")],
                       vectors.Settings())
    assert (scripted.requests, slept) == (requests, waits), err.value


def test_a_bad_certificate_is_final(conn, scripted, clock, monkeypatch):
    calls = []

    def open_(request, timeout):
        calls.append(timeout)
        raise urllib.error.URLError(ssl.SSLCertVerificationError("bad certificate"))
    monkeypatch.setattr(llmdap, "_OPENER", types.SimpleNamespace(open=open_))
    with pytest.raises(llmdap.EgressError, match="unreachable"):
        chat(conn, scripted.bridge())
    assert len(calls) == 1 and clock.waits == []


@pytest.mark.parametrize("error", [
    TimeoutError("early"), urllib.error.URLError(TimeoutError("early")),
    ssl.SSLEOFError("cut off"), urllib.error.URLError(ssl.SSLEOFError("cut off"))])
def test_a_network_error_with_time_left_is_sent_again(conn, scripted, clock, monkeypatch, error):
    real, calls = llmdap._OPENER, []

    def open_(request, timeout):
        calls.append(timeout)
        if len(calls) == 1:
            raise error
        return real.open(request, timeout=timeout)
    monkeypatch.setattr(llmdap, "_OPENER", types.SimpleNamespace(open=open_))
    chat(conn, scripted.bridge())
    assert len(calls) == 2 and calls[0] == 120 and 118 < calls[1] < 120    # the second attempt gets what is left


def test_no_attempt_starts_after_the_limit(conn, scripted, clock):
    def slow_check():
        clock.now += 200
    scripted.steps = [429] * 9
    with llmdap.before_retry(slow_check), pytest.raises(llmdap.EgressError, match="429"):
        chat(conn, scripted.bridge())
    assert scripted.requests == 1


def test_a_gateway_that_is_down_gets_one_more_try(conn, clock):
    with pytest.raises(llmdap.EgressError, match="unreachable"):
        chat(conn, llmdap.Bridge("http://127.0.0.1:9", "local", "k", "local"))
    assert rows(conn) == [(None, "not_sent:unreachable")] * 2 and len(clock.waits) == 1


def test_the_egress_check_runs_before_each_attempt(conn, scripted, clock, monkeypatch):  # C3
    checks = []

    def check(*args):
        checks.append(1)
        if len(checks) == 2:                            # the policy changed while the call waited
            raise llmdap.PolicyRefused("egress policy forbids it")
    monkeypatch.setattr(llmdap, "_check_egress", check)
    scripted.steps = [429]
    with pytest.raises(llmdap.PolicyRefused):
        chat(conn, scripted.bridge())
    assert scripted.requests == 1 and len(checks) == 2
    assert rows(conn) == [(429, "http 429"), (None, "not_sent:egress_policy")]


def test_a_health_probe_is_one_attempt(conn, scripted, clock):  # it says how the dependency is now
    scripted.steps = [503]
    out = health.check(conn, Actor(U), scripted.bridge(), "qwen", retrieval.Stages())
    assert out["chat"] is False and out["llmdap"] is True and scripted.requests == 1


@pytest.mark.parametrize("change,ends", [
    ("cancel_requested_at = now()", ("cancelled", None)),
    ("lease_until = now() - interval '1 second'", ("failed", "interrupted"))])
def test_a_stopped_job_sends_no_further_attempt(app_env, conn, scripted, change, ends):  # noqa: F811
    _app, _, dsn = app_env
    actor = Actor(U)
    job, _ = jobs.submit(conn, actor, Q, server.search.Scope())
    claimed = jobs.claim(conn)

    def stop():
        with db.connect(dsn) as other:
            other.execute(f"UPDATE ask_job SET {change} WHERE id = %s", (job["job_id"],))
    scripted.steps, scripted.on_request = [429] * 9, stop
    jobs.run(conn, dsn, claimed, run_ask(scripted), server._safe_error)
    state = jobs.status(conn, actor, job["job_id"])
    assert (state["status"], state["error"]) == ends and scripted.requests == 1


def test_a_busy_gateway_does_not_fail_the_job(app_env, conn, scripted):  # noqa: F811
    _app, _, dsn = app_env
    actor = Actor(U)
    job, _ = jobs.submit(conn, actor, Q, server.search.Scope())
    scripted.steps = [429, "drop"]
    assert jobs.work_one(conn, dsn, run_ask(scripted), server._safe_error)
    assert jobs.status(conn, actor, job["job_id"])["status"] == "succeeded" and scripted.requests == 3
    assert conn.execute("SELECT count(*) FROM ask_job").fetchone() == conn.execute(
        "SELECT count(*) FROM answer").fetchone() == (1,)
