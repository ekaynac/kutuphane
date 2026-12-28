"""Showcase web server for the Kütüphane demo.

It does four jobs, all under the path prefix DEMO_TABAN:
  1. It serves the static single-page app.
  2. It proxies a strict allow-list of Core routes. Each persona has its own token, read from the seed file server of Core.
     The token never goes to the browser.
  3. It reads three read-only views from the database: model calls, erasure records, the package story.
  4. It answers the health check.

Only the Python standard library and psycopg are used.
"""
import hashlib
import http.client
import json
import logging
import os
import re
import signal
import threading
import time
import urllib.parse
from collections import deque
from concurrent import futures
from datetime import date, datetime, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID, uuid4

log = logging.getLogger("vitrin")

# --- settings ------------------------------------------------------------------------------------------------

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
SEED = urllib.parse.urlsplit(os.environ.get("CEKIRDEK_DOSYA_URL", "http://core:8081/"))
SEED_TTL = float(os.environ.get("DOSYA_ONBELLEK_SN", "10"))  # seconds that a seed file is kept
SEED_TIMEOUT = 2
MAX_SEED = 64 * 1024
CORE = urllib.parse.urlsplit(os.environ.get("CORE_URL", "http://core:8080"))
PORT = int(os.environ.get("PORT", "8080"))
PACKAGE_BOOK = os.environ.get("PAKET_KITAP", "tedarikci-paketi")
JOURNAL = os.environ.get("DEFTER", "ajan-defteri")

PERSONAS = ("ayse", "misafir", "asistan", "kurator")
MAX_BODY = 16 * 1024            # a request body from the browser
MAX_UPSTREAM = 4 * 1024 * 1024  # a Core response that we pass on
MAX_QUERY = 4096
CORE_TIMEOUT = float(os.environ.get("CORE_TIMEOUT", "30"))  # seconds; long answers use a background job
CORE_END_SECONDS = 600          # a search or a note that ran into CORE_TIMEOUT has ended in Core by then
# Core can still use the model for a search or a note that we lost: the connection broke, or this server started again.
# The place stays taken this long. The retries of Core take at most 10 s of a search; QUEUE_SECONDS is longer, so
# visitors wait and get no error.
LOST_CALL_SECONDS = float(os.environ.get("LOST_CALL_SECONDS", "20"))
ASK_PER_MINUTE = int(os.environ.get("ASK_PER_MINUTE", "20"))  # model calls per minute: search and ask together
# The bridge allows this subject 2 model calls at the same time (#306). Core runs 1 ask job at a time
# (KUTUPHANE_JOB_WORKERS), and the stages of a job, a search or a note run one after the other. So 1 more call fits.
MODEL_CONCURRENCY = int(os.environ.get("MODEL_CONCURRENCY", "1"))  # searches and notes at the same time
ASK_JOBS = int(os.environ.get("ASK_JOBS", "3"))  # open ask jobs; Core itself refuses a fourth of one persona
QUEUE_SIZE = int(os.environ.get("QUEUE_SIZE", "8"))  # calls that may wait for their turn, all visitors together
QUEUE_SECONDS = float(os.environ.get("QUEUE_SECONDS", "30"))  # how long a call waits for its turn
BUSY = "Model şu an yoğun ve sıra dolu; birkaç saniye sonra yeniden dene."
JOB_CANCEL_SECONDS = float(os.environ.get("JOB_CANCEL_SECONDS", "300"))  # an ask job that runs longer is cancelled
JOB_CHECK_SECONDS = float(os.environ.get("JOB_CHECK_SECONDS", "5"))  # how often one thread asks Core about held jobs
JOB_ENDED = {"succeeded", "failed", "cancelled"}
NOTES_PER_HOUR = int(os.environ.get("NOTES_PER_HOUR", "30"))

NOTE_KINDS = ("finding", "decision_proposal", "dead_end", "convention", "lesson", "test_result")
NOTE_ORIGINS = ("human", "assisted", "model", "tool", "unknown")
NOT_SENT = "not_sent:egress_policy"  # model_call.error of a call that our own egress check stopped


def normalize_base(value: str) -> str:
    """'/poc/x', 'poc/x/' and '/poc/x/' all become '/poc/x/'; empty becomes '/'."""
    return "/" + value.strip("/") + "/" if value.strip("/") else "/"


BASE = normalize_base(os.environ.get("DEMO_TABAN", "/"))

# --- allow-list of Core routes -------------------------------------------------------------------------------

ID = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"
SLUG = r"[a-z0-9][a-z0-9-]{0,62}"
ALLOWED = (
    ("GET", re.compile(r"books\Z")),
    ("GET", re.compile(rf"books/{SLUG}/files\Z")),
    ("GET", re.compile(rf"files/{SLUG}/[^/]+/.+\Z")),
    ("GET", re.compile(r"search\Z")),
    ("GET", re.compile(r"citation\Z")),
    ("GET", re.compile(rf"answers/{ID}\Z")),
    ("GET", re.compile(rf"jobs/{ID}\Z")),
    ("GET", re.compile(rf"jobs/{ID}/result\Z")),
    ("GET", re.compile(r"feed\Z")),
    ("GET", re.compile(r"notes\Z")),
    ("GET", re.compile(rf"notes/{SLUG}/nt_[0-9a-f]{{64}}/neighbours\Z")),
    ("GET", re.compile(r"whoami\Z")),
    ("POST", re.compile(r"ask\Z")),
    ("POST", re.compile(rf"jobs/{ID}/cancel\Z")),
    ("POST", re.compile(r"notes\Z")),
)


def canonical_path(raw: str) -> str | None:
    """The Core path below /v1/ that every later step uses: decoded once, and nothing else. None when the path is not
    clean: an encoded slash, a second layer of encoding (a `%` left after the decode), bytes that are not UTF-8, a
    control character or backslash, or an empty, `.` or `..` segment. Authorization, body checks and the forwarded
    request all use this one value, so they cannot disagree about what the request is."""
    if "%2f" in raw.lower():
        return None
    try:
        path = urllib.parse.unquote(raw, errors="strict")
    except UnicodeDecodeError:
        return None
    if "%" in path or any(ord(c) < 32 or c == "\\" for c in path):
        return None
    if any(seg in ("", ".", "..") for seg in path.split("/")):
        return None
    return path


def allowed(method: str, persona: str, path: str) -> bool:
    """`path` is canonical (see `canonical_path`)."""
    if method == "POST" and path == "notes" and persona != "asistan":
        return False
    return any(m == method and rx.match(path) for m, rx in ALLOWED)


# --- small helpers ---------------------------------------------------------------------------------------------

def to_json(value) -> bytes:
    def default(o):
        if isinstance(o, (datetime, date)):
            return o.isoformat()
        if isinstance(o, (bytes, bytearray, memoryview)):
            return bytes(o).hex()
        if isinstance(o, Decimal):
            return float(o)
        if isinstance(o, UUID):
            return str(o)
        raise TypeError(type(o).__name__)
    return json.dumps(value, default=default, ensure_ascii=False).encode("utf-8")


class Limiter:
    """A sliding window over all visitors. The gateway hides client addresses, so the limit is global."""

    def __init__(self, count: int, seconds: float):
        self.count, self.seconds, self.hits, self.lock = count, seconds, deque(), threading.Lock()

    def take(self) -> bool:
        now = time.monotonic()
        with self.lock:
            while self.hits and now - self.hits[0] > self.seconds:
                self.hits.popleft()
            if len(self.hits) >= self.count:
                return False
            self.hits.append(now)
            return True


class Slots:
    """At most `count` holders at the same time. `take` waits for its turn in a queue that all `Slots` share: at most
    QUEUE_SIZE callers, each for at most QUEUE_SECONDS. The first caller in the queue is served first."""

    changed = threading.Condition()  # guards every field of every Slots
    waiting = 0  # callers in the shared queue

    def __init__(self, count: int):
        self.count, self.used, self.line = count, 0, deque()

    def take_now(self) -> bool:
        with Slots.changed:
            if self.used >= self.count or self.line:
                return False
            self.used += 1
            return True

    def take(self) -> bool:
        if self.take_now():
            return True
        me, deadline = object(), time.monotonic() + QUEUE_SECONDS
        with Slots.changed:
            if Slots.waiting >= QUEUE_SIZE:
                return False
            Slots.waiting += 1
            self.line.append(me)
            try:
                while self.used >= self.count or self.line[0] is not me:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return False
                    Slots.changed.wait(left)
                self.used += 1
                return True
            finally:
                Slots.waiting -= 1
                self.line.remove(me)
                Slots.changed.notify_all()  # the next one in the line may go now

    def release(self) -> None:
        with Slots.changed:
            if self.used < 1:
                raise RuntimeError("a slot was given back twice")
            self.used -= 1
            Slots.changed.notify_all()


MODEL_LIMIT = Limiter(ASK_PER_MINUTE, 60)  # one budget for search and ask
CALL_SLOTS = Slots(MODEL_CONCURRENCY)  # held until Core answers, also when the visitor got a timeout before that
ASK_SLOTS = Slots(ASK_JOBS)  # held until the job ends (see HeldJobs)
SLOTS_OF = {("GET", "search"): CALL_SLOTS, ("POST", "notes"): CALL_SLOTS, ("POST", "ask"): ASK_SLOTS}
# (principal, on_behalf_of) of each persona in Core (core/baslat.py): a job found in the database is checked with the
# token of its persona, because Core answers 404 to everyone else
JOB_OWNERS = {("user:ayse.yilmaz", None): "ayse", ("user:misafir", None): "misafir",
              ("user:demo.kurator", None): "kurator", ("agent:demo-asistan", "user:ayse.yilmaz"): "asistan"}


def json_field(data: bytes, key: str):
    """One field of a JSON object reply of Core; None when the reply is not a JSON object."""
    try:
        obj = json.loads(data)
    except ValueError:
        return None
    return obj.get(key) if isinstance(obj, dict) else None


class HeldJobs:
    """Background ask jobs. The model works after Core answered 202, so each job keeps its ask slot until Core says
    that the job ended or is gone. A job that runs longer than JOB_CANCEL_SECONDS is cancelled, and keeps its slot until
    it stops; Core fails a job whose worker stops, so no slot is held for ever.

    One thread asks Core about the held jobs every JOB_CHECK_SECONDS, whatever the traffic. A visitor request never
    asks Core about a job that is not its own: when all slots are taken, a new ask waits in the queue (see Slots).

    An ask whose reply from Core was lost also keeps its slot: Core may have made the job. The check thread sends the
    same ask again (same idempotency key) to learn the job, and cancels it, because nobody waits for its answer.

    A restarted web server does not know the jobs of the last one, and Core still runs them. Before the first ask it
    reads the open ask jobs from the database and holds a slot for each (see `recover`); until then an ask gets 503.
    A job that gets no slot (more open jobs than slots) waits for the slot of the next job that ends.
    Searches that Core still runs for the last web server are not known: they end within seconds."""

    def __init__(self):
        self.jobs: dict[str, tuple[str, float]] = {}  # job id -> (persona, time to cancel)
        self.cancelled: set[str] = set()  # jobs whose cancel Core answered
        self.lost: dict[str, tuple[str, bytes]] = {}  # idempotency key -> (persona, body) of an ask with no reply
        self.waiting: list[str] = []  # held jobs without a slot: each takes the slot of the next held job that ends
        self.ready = threading.Event()  # set when the open jobs of the last web server are held
        self.lock = threading.Lock()

    def start(self) -> None:
        """One try now, before the server takes requests, and the next tries in the check thread."""
        self.try_recover()
        threading.Thread(target=self.run, name="job-check", daemon=True).start()

    def try_recover(self) -> None:
        try:
            if self.recover():
                self.ready.set()
        except Exception:  # the next try is in a second
            log.exception("reading the open jobs failed")

    def recover(self) -> bool:
        """Hold the ask jobs that Core still runs. False when that is not known yet (try again).

        The DSN comes from the seed. When the file server answers 404 for it, the seed has not finished: it removed
        the files and then dropped the database, so no job of an earlier web server runs. A file server that does not
        answer, or a database that refuses the query, proves nothing."""
        try:
            rows = db_query("SELECT id, principal, on_behalf_of FROM ask_job WHERE status IN ('queued', 'running')")
        except DbError:
            return seed_missing("vitrin_okur.dsn")
        cancel_at = time.monotonic() + JOB_CANCEL_SECONDS
        found = 0
        with self.lock:
            for row in rows:
                persona = JOB_OWNERS.get((row["principal"], row["on_behalf_of"]))
                if persona is None or row["id"] in self.jobs:
                    continue  # only the personas of the showcase ask; a job held already has its slot
                self.jobs[row["id"]] = (persona, cancel_at)
                if not ASK_SLOTS.take_now():
                    self.waiting.append(row["id"])
                found += 1
        log.info("open ask jobs of the last web server: %d", found)
        return True

    def run(self) -> None:
        while not self.ready.is_set():
            time.sleep(min(1.0, JOB_CHECK_SECONDS))
            self.try_recover()
        while True:
            time.sleep(JOB_CHECK_SECONDS)
            try:
                self.reap()
            except Exception:  # the next round tries again
                log.exception("job check failed")

    def hold_lost(self, persona: str, body: bytes) -> bool:
        """Keep the caller's slot for an ask that Core may have taken. False when the body has no idempotency key."""
        key = json_field(body, "idempotency_key")
        if not isinstance(key, str):
            return False
        with self.lock:
            self.lost[key] = (persona, body)
        return True

    def find_lost(self, key: str, persona: str, body: bytes) -> None:
        """Send a lost ask again. Core gives the job of the first ask, or makes the job now; it is cancelled in the
        next step. Only two answers prove that Core has no job for the key, and free the slot: 400 (the same body was
        refused the first time too) and 429 (Core looks the key up before it counts the open jobs). Any other answer
        keeps the slot for the next round; a 401 also drops the cached tokens, so the next round reads them again."""
        token = token_of(persona)
        if token is None:
            return
        try:
            status, _h, data = core_call("POST", "/v1/ask", token, body, timeout=3)
        except CoreError:
            return
        job_id = json_field(data, "job_id") if status in (200, 202) else None
        if not isinstance(job_id, str) and status not in (400, 429):
            if status == 401:
                drop_seed_cache()
            return
        with self.lock:
            del self.lost[key]
            if isinstance(job_id, str):
                self.jobs[job_id] = (persona, 0.0)  # cancel it now: the visitor got an error, not the job
        if not isinstance(job_id, str):
            ASK_SLOTS.release()

    def hold(self, job_id: str, persona: str) -> None:
        """Keep the caller's slot for the job. Each ask has its own idempotency key, so Core makes a new job for it."""
        with self.lock:
            self.jobs[job_id] = (persona, time.monotonic() + JOB_CANCEL_SECONDS)

    def end(self, job_id: str, persona: str) -> None:
        """Free the slot of the job. Only its own persona can: Core answers 404 to everyone else."""
        with self.lock:
            held = self.jobs.get(job_id)
            if held is None or held[0] != persona:
                return
            del self.jobs[job_id]
            self.cancelled.discard(job_id)
            if job_id in self.waiting:
                self.waiting.remove(job_id)  # it had no slot
                return
            if self.waiting:
                self.waiting.pop(0)  # the slot goes to a held job that had none
                return
        ASK_SLOTS.release()

    def reap(self) -> None:
        """One round of the check thread: ask Core about every held job, free the slots of the jobs that ended or are
        gone, and cancel the jobs that run too long (Core answers a cancel with the status of the job). A cancel that
        Core did not answer is sent again in the next round."""
        with self.lock:
            lost = list(self.lost.items())
        for key, (persona, body) in lost:
            self.find_lost(key, persona, body)
        now = time.monotonic()
        with self.lock:
            held = list(self.jobs.items())
            due = {job_id for job_id, (_p, cancel_at) in held if now >= cancel_at} - self.cancelled
        for job_id, (persona, _c) in held:
            cancel = job_id in due
            ended, answered = job_check(job_id, persona, cancel)
            if cancel and answered:
                with self.lock:
                    self.cancelled.add(job_id)
            if ended:
                self.end(job_id, persona)


def job_check(job_id: str, persona: str, cancel: bool = False) -> tuple[bool, bool]:
    """(ended, answered): whether Core says that the job ended or is gone, and whether Core answered at all.
    With `cancel`, the job is cancelled first."""
    token = token_of(persona)
    if token is None:
        return False, False  # no proof that the job ended; after a reseed, Core answers the new token with 404
    target = "/v1/jobs/" + urllib.parse.quote(job_id, safe="") + ("/cancel" if cancel else "")
    try:
        status, _h, data = core_call("POST" if cancel else "GET", target, token, b"" if cancel else None, timeout=3)
    except CoreError:
        return False, False
    if status == 404:
        return True, True
    if status == 200:
        return json_field(data, "status") in JOB_ENDED, True
    return False, False


HELD_JOBS = HeldJobs()
NOTE_LIMIT = Limiter(NOTES_PER_HOUR, 3600)

_seed_cache: dict[str, tuple[float, str | None]] = {}
_seed_lock = threading.Lock()


def seed_file(name: str) -> str | None:
    """A seed file from Core's file server, as text. None when Core has not seeded it yet (404), or does not answer.
    The answer is cached for a few seconds; a miss is cached for less, so a new seed shows up soon."""
    now = time.monotonic()
    with _seed_lock:
        hit = _seed_cache.get(name)
    if hit and hit[0] > now:
        return hit[1]
    text = None
    try:
        conn = http.client.HTTPConnection(SEED.hostname, SEED.port or 80, timeout=SEED_TIMEOUT)
        try:
            conn.request("GET", SEED.path.rstrip("/") + "/" + name)
            resp = conn.getresponse()
            data = resp.read(MAX_SEED + 1)
            if resp.status == 200 and len(data) <= MAX_SEED:
                text = data.decode("utf-8").strip() or None
        finally:
            conn.close()
    except (OSError, http.client.HTTPException, UnicodeDecodeError):
        text = None
    with _seed_lock:
        _seed_cache[name] = (now + (SEED_TTL if text is not None else min(SEED_TTL, 2.0)), text)
    return text


def seed_missing(name: str) -> bool:
    """True only when the file server answers 404 for the file (not cached): the seed has not written it."""
    try:
        conn = http.client.HTTPConnection(SEED.hostname, SEED.port or 80, timeout=SEED_TIMEOUT)
        try:
            conn.request("GET", SEED.path.rstrip("/") + "/" + name)
            resp = conn.getresponse()
            resp.read(MAX_SEED + 1)
            return resp.status == 404
        finally:
            conn.close()
    except (OSError, http.client.HTTPException):
        return False


def drop_seed_cache() -> None:
    """Core refused our token or is busy: the nightly reseed may have changed the files. Read them again."""
    with _seed_lock:
        _seed_cache.clear()


def token_of(persona: str) -> str | None:
    return seed_file(f"{persona}.jwt")


def ready_info() -> dict | None:
    text = seed_file("hazir.json")
    if text is None:
        return None
    try:
        info = json.loads(text)
    except ValueError:
        return None
    return info if isinstance(info, dict) else None


# --- Core client -----------------------------------------------------------------------------------------------

class CoreError(Exception):
    pass


class CoreLost(CoreError):
    """The request went out, and the connection ended without a reply. Core may still work on it."""


class CoreSlow(CoreError):
    """No reply in CORE_TIMEOUT, but Core still works on the request. `call` is done when Core answers."""

    def __init__(self, call: futures.Future):
        super().__init__("no reply in time")
        self.call = call


def core_call(method: str, path: str, token: str | None = None, body: bytes | None = None, headers: dict | None = None,
              timeout: float = CORE_TIMEOUT) -> tuple[int, dict, bytes]:
    """One request to Core. `path` includes the query. Returns (status, lower-case headers, body)."""
    send = {"Accept": "application/json", **(headers or {})}
    if token:
        send["Authorization"] = f"Bearer {token}"
    if body is not None:
        send.setdefault("Content-Type", "application/json")
    conn = http.client.HTTPConnection(CORE.hostname, CORE.port or 80, timeout=timeout)
    try:
        conn.connect()
    except OSError as exc:
        raise CoreError(type(exc).__name__) from exc
    try:
        conn.request(method, path, body=body, headers=send)
        resp = conn.getresponse()
        data = resp.read(MAX_UPSTREAM + 1)
        if len(data) > MAX_UPSTREAM:
            raise CoreError("response too large")
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    except (OSError, http.client.HTTPException) as exc:
        raise CoreLost(type(exc).__name__) from exc
    finally:
        conn.close()


def free_call_slot(error: BaseException | None) -> None:
    """Give back the place of a search or a note that ended with `error`, when Core no longer uses the model for it."""
    if isinstance(error, CoreSlow):
        error.call.add_done_callback(lambda call: free_call_slot(call.exception()))  # at once when it is done already
    elif isinstance(error, CoreLost):
        free_call_slot_later()
    else:
        CALL_SLOTS.release()


def free_call_slot_later() -> None:
    timer = threading.Timer(LOST_CALL_SECONDS, CALL_SLOTS.release)
    timer.daemon = True
    timer.start()


def hold_call_slots_of_the_last_server() -> None:
    while CALL_SLOTS.take_now():
        free_call_slot_later()


def watched_core_call(method: str, path: str, token: str, body: bytes | None) -> tuple[int, dict, bytes]:
    """`core_call` in its own thread. The caller waits at most CORE_TIMEOUT and then gets CoreSlow; the thread keeps the
    connection, so we learn when Core stops to use the model."""
    call = futures.Future()

    def run():
        try:
            call.set_result(core_call(method, path, token, body, timeout=CORE_END_SECONDS))
        except Exception as exc:  # noqa: BLE001 - the waiting caller gets it, whatever it is
            call.set_exception(exc)
    threading.Thread(target=run, daemon=True).start()
    try:
        return call.result(CORE_TIMEOUT)
    except futures.TimeoutError:
        raise CoreSlow(call) from None


def core_json(path: str, persona: str, method: str = "GET", body: dict | None = None):
    """(status, parsed JSON or None). Used for the story routes; raises CoreError when Core is not reachable."""
    token = token_of(persona)
    if token is None:
        raise CoreError("no token")
    status, _h, data = core_call(method, path, token, None if body is None else json.dumps(body).encode())
    try:
        return status, json.loads(data) if data else None
    except ValueError:
        return status, None


# --- MCP tool list ---------------------------------------------------------------------------------------------

MODERN, LEGACY = "2026-07-28", "2025-11-25"
_mcp_host: str | None = None


def _mcp_post(token: str, body: dict, headers: dict, host: str | None) -> tuple[int, dict | None]:
    send = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", **headers}
    if host:
        send["Host"] = host
    status, head, data = core_call("POST", "/mcp", token, json.dumps(body).encode(), send)
    text = data.decode("utf-8", "replace")
    if head.get("content-type", "").startswith("text/event-stream"):
        lines = [ln[5:].strip() for ln in text.splitlines() if ln.startswith("data:")]
        text = lines[-1] if lines else ""
    try:
        return status, json.loads(text) if text.strip().startswith("{") else None
    except ValueError:
        return status, None


def _public_host() -> str | None:
    """Core checks `Host` against the host of its public URL. The protected-resource metadata names that URL."""
    status, _h, data = core_call("GET", "/.well-known/oauth-protected-resource")
    if status != 200:
        return None
    try:
        return urllib.parse.urlsplit(json.loads(data)["resource"]).netloc or None
    except (ValueError, KeyError, TypeError):
        return None


def _tools_list(token: str, host: str | None) -> tuple[int, dict | None, str]:
    meta = {"io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {"name": "kutuphane-vitrin", "version": "1"}}
    status, msg = _mcp_post(token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": meta}},
                            {"MCP-Protocol-Version": MODERN, "Mcp-Method": "tools/list"}, host)
    if status == 200 and msg and "result" in msg:
        return status, msg, MODERN
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": LEGACY, "capabilities": {},
                       "clientInfo": {"name": "kutuphane-vitrin", "version": "1"}}}
    s0, m0 = _mcp_post(token, init, {}, host)
    if s0 != 200:
        return s0, m0, LEGACY
    status, msg = _mcp_post(token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                            {"MCP-Protocol-Version": LEGACY}, host)
    return status, msg, LEGACY


def mcp_tools() -> tuple[int, dict]:
    global _mcp_host
    token = token_of("asistan")
    if token is None:
        return 503, {"error": "no token for the assistant"}
    try:
        status, msg, version = _tools_list(token, _mcp_host)
        if status == 421:  # wrong Host: learn the public host once and try again
            _mcp_host = _public_host()
            status, msg, version = _tools_list(token, _mcp_host)
    except CoreError as exc:
        return 502, {"error": f"core not reachable ({exc})"}
    if status != 200 or not msg or "result" not in msg:
        return 502, {"error": f"MCP tools/list failed (HTTP {status})", "detail": (msg or {}).get("error")}
    return 200, {"protocol": version, "tools": msg["result"].get("tools", []), "ttl_ms": msg["result"].get("ttlMs")}


# --- database views ------------------------------------------------------------------------------------------

class DbError(Exception):
    pass


def db_query(sql: str, params=()) -> list[dict]:
    """One read-only query as the showcase role. The DSN comes from the seed files."""
    dsn = seed_file("vitrin_okur.dsn")
    if not dsn:
        raise DbError("no database DSN yet")
    import psycopg
    from psycopg.rows import dict_row
    try:
        with psycopg.connect(dsn, connect_timeout=3, autocommit=True, row_factory=dict_row,
                             options="-c default_transaction_read_only=on -c statement_timeout=5000") as conn:
            return conn.execute(sql, params).fetchall()
    except psycopg.Error as exc:
        drop_seed_cache()  # the DSN may be from before a reseed
        raise DbError(type(exc).__name__) from exc


def db_soft(sql: str, params=()) -> list[dict]:
    """A query for a detail that the story can do without (the role may lack the right): [] on a database error."""
    try:
        return db_query(sql, params)
    except DbError as exc:
        log.warning("optional query failed: %s", exc)
        return []


def model_calls(limit: int) -> dict:
    rows = db_query(
        "SELECT id, at, principal, on_behalf_of, route, model, http_status, error, source_books, call_id "
        "FROM model_call ORDER BY id DESC LIMIT %s", (limit,))
    for r in rows:
        err = r["error"]
        status = r["http_status"]
        r["outcome"] = ("not_sent" if err == NOT_SENT else "ok" if err is None and status and 200 <= status < 300
                        else "failed")
    return {"rows": rows}


# Ed25519 verification (RFC 8032), so the erasure signatures can be checked without a native library.
_P = 2 ** 255 - 19
_D = -121665 * pow(121666, _P - 2, _P) % _P
_L = 2 ** 252 + 27742317777372353535851937790883648493
_I = pow(2, (_P - 1) // 4, _P)


def _recover_x(y: int, sign: int):
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _I % _P
    if (x * x - x2) % _P:
        return None
    return x if x & 1 == sign else _P - x


def _add(p, q):
    a, b = (p[1] - p[0]) * (q[1] - q[0]) % _P, (p[1] + p[0]) * (q[1] + q[0]) % _P
    c, d = 2 * p[3] * q[3] * _D % _P, 2 * p[2] * q[2] % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return e * f % _P, g * h % _P, f * g % _P, e * h % _P


def _mul(s: int, pt):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _decompress(raw: bytes):
    y = int.from_bytes(raw, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


_GY = 4 * pow(5, _P - 2, _P) % _P
_G = (_recover_x(_GY, 0), _GY, 1, _recover_x(_GY, 0) * _GY % _P)


def ed25519_verify(public: bytes, signature: bytes, message: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    a, r = _decompress(public), _decompress(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if a is None or r is None or s >= _L:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little") % _L
    left, right = _mul(s, _G), _add(r, _mul(h, a))
    return (left[0] * right[2] - right[0] * left[2]) % _P == 0 and (left[1] * right[2] - right[1] * left[2]) % _P == 0


def fingerprint(raw: bytes) -> str:
    return "ed25519:" + hashlib.sha256(raw).hexdigest()


def raw_public(blob: bytes) -> bytes | None:
    """A raw 32-byte key, or a PEM or DER SubjectPublicKeyInfo of an Ed25519 key (its last 32 bytes)."""
    blob = bytes(blob)
    if len(blob) == 32:
        return blob
    if blob.startswith(b"-----BEGIN"):
        import base64
        try:
            blob = base64.b64decode(b"".join(blob.splitlines()[1:-1]))
        except ValueError:
            return None
    return blob[-32:] if len(blob) == 44 else None


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def installation_keys(signers: set[str]) -> dict[str, bytes]:
    """Raw public keys by fingerprint, for the signers that we can find: the table of trusted keys, and an optional
    PEM file from the seed files."""
    found: dict[str, bytes] = {}
    candidates: list[bytes] = []
    pem = seed_file("kurulum_anahtari.pub.pem")
    if pem:
        candidates.append(pem.encode())
    try:
        candidates += [r["public_key"] for r in db_query("SELECT public_key FROM trusted_key")]
    except DbError:
        pass
    for blob in candidates:
        raw = raw_public(blob)
        if raw and fingerprint(raw) in signers:
            found[fingerprint(raw)] = raw
    return found


def erasures() -> dict:
    """The erasure records and a check of the chain, as `kutuphane erase verify` makes it: link, hash and id of each
    record, and the signature when the public key is known."""
    records = db_query("SELECT seq, id, at, ordered_by, basis, request_ref, summary, prev, hash, signer, signature "
                       "FROM erasure ORDER BY seq")
    items: dict[int, list[dict]] = {}
    for it in db_query("SELECT erasure, kind, ref, sha256 FROM erasure_item ORDER BY erasure, kind, ref"):
        items.setdefault(it["erasure"], []).append(
            {"kind": it["kind"], "ref": it["ref"], "sha256": bytes(it["sha256"]).hex() if it["sha256"] else None})
    erased_files = db_soft(
        "SELECT i.erasure, cv.book, cv.id AS content_id, e->>'path' AS path, (e->>'size')::bigint AS size, "
        "cv.created_at, (b.current_content = cv.id) AS current "
        "FROM erasure_item i JOIN content_version cv ON true "
        "CROSS JOIN LATERAL jsonb_array_elements(cv.manifest) e "
        "LEFT JOIN book b ON b.slug = cv.book "
        "WHERE i.kind = 'digest' AND e->>'sha256' = i.ref ORDER BY cv.created_at, e->>'path'")
    by_seq = {r["seq"]: r["id"] for r in records}
    for f in erased_files:
        f["erasure"] = by_seq.get(f["erasure"])
    keys = installation_keys({r["signer"] for r in records})
    prev, bad = bytes(32), None
    for r in records:
        row_prev, row_hash, sig = bytes(r["prev"]), bytes(r["hash"]), bytes(r["signature"])
        body = {"v": 1, "at": r["at"].astimezone(timezone.utc).isoformat(timespec="microseconds"),
                "ordered_by": r["ordered_by"], "basis": r["basis"], "request_ref": r["request_ref"],
                "items": sorted(items.get(r["seq"], []), key=lambda i: (i["kind"], i["ref"])), "summary": r["summary"]}
        check = {"link": row_prev == prev,
                 "hash": row_hash == hashlib.sha256(row_prev + canonical(body)).digest(),
                 "id": r["id"] == "er_" + row_hash.hex(),
                 "signature": ed25519_verify(keys[r["signer"]], sig, row_hash) if r["signer"] in keys else None}
        r["check"] = check
        r["items"] = items.get(r["seq"], [])
        r["prev"], r["hash"], r["signature"] = row_prev.hex(), row_hash.hex(), sig.hex()
        if bad is None and (not all(v for k, v in check.items() if v is not None)):
            bad = r["seq"]
        prev = row_hash
    return {"records": records, "erased_files": erased_files, "chain": {
        "ok": bad is None, "records": len(records), "first_bad_seq": bad,
        "signatures": "checked" if records and all(r["check"]["signature"] is not None for r in records) else
        "not_checked" if not any(r["check"]["signature"] is not None for r in records) else "partly"}}


def package_story(import_id: int | None) -> dict:
    imports = db_query("SELECT id, status, received_at FROM package_import WHERE book = %s ORDER BY id DESC",
                       (PACKAGE_BOOK,))
    if import_id is None:
        info = ready_info() or {}
        wanted = info.get("import_id")
        import_id = wanted if isinstance(wanted, int) else (imports[0]["id"] if imports else None)
    if import_id is None:
        return {"imports": imports, "import": None}
    rows = db_query(
        "SELECT id, received_at, status, issuer, book, sequence, content_id, manifest, reasons, findings, diff, "
        "decided_by, decided_at, submitted_by, submitted_for, submitted_channel FROM package_import WHERE id = %s",
        (import_id,))
    if not rows:
        return {"imports": imports, "import": None}
    imp = rows[0]
    out = {"imports": imports, "import": imp, "trusted_key": None, "use_policies": [], "publication": None,
           "policy": None, "current_content": None, "api": None}
    if imp["issuer"]:
        keys = db_soft("SELECT fingerprint, name, added_by, added_at, revoked_at FROM trusted_key "
                       "WHERE fingerprint = %s", (imp["issuer"],))
        out["trusted_key"] = keys[0] if keys else None
        out["use_policies"] = db_soft(
            "SELECT id, attesters, policy, created_by, created_at, revoked_at, revoked_by FROM use_policy "
            "WHERE book = %s AND issuer = %s ORDER BY id", (imp["book"], imp["issuer"]))
    pubs = db_soft(
        "SELECT id, book, content_id, profile_id, policy_id, published_at, approved_by, channel, acceptance, "
        "acceptance_legacy, use_policy, act FROM publication WHERE package_import = %s ORDER BY id DESC LIMIT 1",
        (import_id,))
    if pubs:
        out["publication"] = pubs[0]
        docs = db_soft("SELECT doc FROM policy_version WHERE id = %s", (pubs[0]["policy_id"],))
        out["policy"] = docs[0]["doc"] if docs else None
    if imp["book"]:
        cur = db_soft("SELECT current_content FROM book WHERE slug = %s", (imp["book"],))
        out["current_content"] = cur[0]["current_content"] if cur else None
    try:  # the submitter sees the status over HTTP; a package that arrived by the CLI has no submitter
        status, body = core_json(f"/v1/packages/{import_id}", "kurator")
        out["api"] = body if status == 200 else None
    except CoreError:
        pass
    return out


# --- HTTP handler ----------------------------------------------------------------------------------------------

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
       "connect-src 'self'; base-uri 'self'; form-action 'none'; frame-ancestors 'none'")
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
                ".woff2": "font/woff2", ".svg": "image/svg+xml", ".txt": "text/plain; charset=utf-8"}
PASS_HEADERS = ("content-type", "x-correlation-id")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "kutuphane-vitrin"
    sys_version = ""
    timeout = 30  # an idle keep-alive connection or a slow client gives its thread back

    # -- plumbing
    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args if args else fmt)

    def log_request(self, code="-", size="-"):  # never log the query: it holds the visitor's question
        log.info("%s %s %s", self.command, self.path.split("?", 1)[0], code)

    def send_bytes(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        headers = {"Content-Type": content_type, "Content-Length": str(len(body)), "X-Content-Type-Options": "nosniff",
                   "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY", "Content-Security-Policy": CSP,
                   "Cache-Control": "no-store", **(extra or {})}
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status: int, value, extra: dict | None = None) -> None:
        self.send_bytes(status, to_json(value), "application/json; charset=utf-8", extra)

    def fail(self, status: int, message: str, retry_after: int | None = None) -> None:
        self.send_json(status, {"error": message}, None if retry_after is None else {"Retry-After": str(retry_after)})

    def read_body(self) -> bytes | None:
        """The request body, or None after an error answer (too large, or not a length)."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            self.fail(413 if length > 0 else 400, "body too large" if length > 0 else "bad Content-Length")
            return None
        return self.rfile.read(length) if length else b""

    # -- routing
    def do_HEAD(self):
        self.route()

    def do_GET(self):
        self.route()

    def do_POST(self):
        self.route()

    def do_PUT(self):
        self.fail(405, "method not allowed")

    do_DELETE = do_PATCH = do_PUT

    def route(self) -> None:
        split = urllib.parse.urlsplit(self.path)
        path, query = split.path, split.query
        if path + "/" == BASE:
            self.send_response(308)
            self.send_header("Location", BASE)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if not path.startswith(BASE):
            self.fail(404, "not found")
            return
        rel = path[len(BASE):]
        try:
            if rel == "" and self.command in ("GET", "HEAD"):
                self.serve_index()
            elif rel.startswith("static/") and self.command in ("GET", "HEAD"):
                self.serve_static(rel[len("static/"):])
            elif rel == "saglik" and self.command in ("GET", "HEAD"):
                self.health()
            elif rel.startswith("api/k/"):
                self.proxy(rel[len("api/k/"):], query)
            elif rel.startswith("api/") and self.command in ("GET", "HEAD"):
                self.api(rel[len("api/"):], urllib.parse.parse_qs(query))
            else:
                self.fail(404, "not found")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:  # last line of defence: log the cause, show no detail
            log.exception("unhandled error on %s", path)
            if not self.wfile.closed:
                self.fail(500, "internal error")

    # -- static files
    def serve_index(self) -> None:
        html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__TABAN__", BASE)
        self.send_bytes(200, html.encode(), STATIC_TYPES[".html"], {"Cache-Control": "no-cache"})

    def serve_static(self, rel: str) -> None:
        target = (STATIC / urllib.parse.unquote(rel)).resolve()
        if not target.is_relative_to(STATIC) or not target.is_file() or target.suffix not in STATIC_TYPES:
            self.fail(404, "not found")
            return
        cache = "public, max-age=86400" if target.suffix == ".woff2" else "no-cache"
        self.send_bytes(200, target.read_bytes(), STATIC_TYPES[target.suffix], {"Cache-Control": cache})

    # -- health
    def health(self) -> None:
        try:
            status, _h, _d = core_call("GET", "/healthz", timeout=3)
        except CoreError:
            status = 0
        if status != 200:
            self.send_bytes(503, b"core not ready", "text/plain; charset=utf-8")
        elif ready_info() is None:
            self.send_bytes(503, b"seed not ready", "text/plain; charset=utf-8")
        else:
            self.send_bytes(200, b"ok", "text/plain; charset=utf-8")

    # -- own JSON routes
    def api(self, name: str, query: dict) -> None:
        if name == "durum":
            try:
                status, _h, _d = core_call("GET", "/healthz", timeout=3)
                core = {"ok": status == 200, "http": status}
            except CoreError as exc:
                core = {"ok": False, "http": None, "error": str(exc)}
            self.send_json(200, {"ready": ready_info(), "core": core, "server_time": datetime.now(timezone.utc)})
        elif name == "sira":  # the page asks this while a call of its visitor waits
            with Slots.changed:
                state = {"running": min(ASK_SLOTS.used, 1) + CALL_SLOTS.used, "waiting": Slots.waiting}
            self.send_json(200, state)
        elif name == "mcp/araclar":
            status, body = mcp_tools()
            self.send_json(status, body)
        elif name in ("kayit/model-calls", "kayit/silmeler", "hikaye/paket"):
            self.db_route(name, query)
        else:
            self.fail(404, "not found")

    def db_route(self, name: str, query: dict) -> None:
        try:
            if name == "kayit/model-calls":
                raw = (query.get("limit") or ["50"])[0]
                if not raw.isdigit() or not 1 <= int(raw) <= 200:
                    self.fail(400, "limit must be an integer from 1 to 200")
                    return
                body = model_calls(int(raw))
            elif name == "kayit/silmeler":
                body = erasures()
            else:
                raw = (query.get("id") or [None])[0]
                if raw is not None and not raw.isdigit():
                    self.fail(400, "id must be an integer")
                    return
                body = package_story(int(raw) if raw else None)
        except DbError as exc:
            log.warning("database route %s failed: %s", name, exc)
            self.fail(503, "Kayıt veritabanına şu an ulaşılamıyor; biraz sonra yeniden dene.")
            return
        self.send_json(200, body)

    # -- the Core proxy
    def proxy(self, rest: str, query: str) -> None:
        persona, _, tail = rest.partition("/")
        if persona not in PERSONAS:
            self.fail(404, "unknown persona")
            return
        method = "GET" if self.command == "HEAD" else self.command
        path = canonical_path(tail[3:]) if tail.startswith("v1/") else None
        if path is None or len(query) > MAX_QUERY or not allowed(method, persona, path):
            if method == "POST":
                self.close_connection = True  # the body stays unread
            self.fail(403, "this route is not part of the showcase")
            return
        body = None
        if method == "POST":
            raw = self.read_body()
            if raw is None:
                return
            body = self.checked_body(persona, path, raw)
            if body is None:
                return
        slots = SLOTS_OF.get((method, path))
        if slots is not None and not self.take_model_slot(slots):
            return
        held = False
        try:
            try:
                call = watched_core_call if slots is CALL_SLOTS else core_call
                reply = self.ask_core(call, method, persona, path, query, body)
            except CoreError as exc:
                log.warning("core call failed: %s %s: %s", method, path, exc)
                if slots is CALL_SLOTS:
                    free_call_slot(exc)
                    held = True  # by free_call_slot, until Core no longer uses the model
                elif slots is ASK_SLOTS:
                    held = HELD_JOBS.hold_lost(persona, body)  # Core may have taken the job
                self.fail(502, "the library core did not answer")
                return
            if reply is not None:
                status, head, data = reply
                held = self.track_job(method, persona, path, status, data, body)  # before the write, which can fail
                self.send_core_reply(path, status, head, data)
        finally:
            if slots is not None and not held:
                slots.release()

    def track_job(self, method: str, persona: str, path: str, status: int, data: bytes, body: bytes | None) -> bool:
        """True when an ask keeps the slot of this request. A 2xx with a job id holds that job. Only a 4xx proves that
        Core made no job (it refused this request). Any other reply (5xx, a 2xx without a job id, a broken body)
        leaves it open, so the ask is handled as one with a lost reply. A reply that shows that a job ended frees the
        slot of that job."""
        if (method, path) == ("POST", "ask"):
            job_id = json_field(data, "job_id") if 200 <= status < 300 else None
            if isinstance(job_id, str):
                HELD_JOBS.hold(job_id, persona)
                return True
            if 400 <= status < 500:
                return False
            return HELD_JOBS.hold_lost(persona, body or b"")
        parts = path.split("/")
        if parts[0] == "jobs" and len(parts) >= 2:
            if status == 404 or (status == 200 and (parts[-1] == "result" or json_field(data, "status") in JOB_ENDED)):
                HELD_JOBS.end(parts[1], persona)
        return False

    def take_model_slot(self, slots: Slots) -> bool:
        """A call that uses the model takes its turn here; it waits in the queue when the model is busy. Search and
        ask also share one budget per minute (a note has its own, see `checked_body`). An ask gets 503 until the open
        jobs of the last web server are held."""
        if slots is ASK_SLOTS and not HELD_JOBS.ready.is_set():
            self.fail(503, "Demo hazırlanıyor; birkaç saniye sonra yeniden dene.")
            return False
        is_note = slots is CALL_SLOTS and self.command == "POST"
        if not is_note and not MODEL_LIMIT.take():  # before the wait: nobody waits for a refusal
            self.fail(429, "Şu an çok fazla soru soruldu; bir dakika bekleyip yeniden dene.", 30)
            return False
        if not slots.take():
            self.fail(429, BUSY, 5)
            return False
        return True

    def ask_core(self, call, method: str, persona: str, path: str, query: str,
                 body: bytes | None) -> tuple[int, dict, bytes] | None:
        """The reply of Core to the request, or None when the visitor got an error from us instead. CoreError when
        Core gave no reply. `call` is `core_call` or `watched_core_call`."""
        token = token_of(persona)
        if token is None:
            self.fail(503, "Demo verisi hazırlanıyor; birkaç dakika sonra yeniden dene.")
            return None
        target = "/v1/" + urllib.parse.quote(path, safe="/") + (f"?{query}" if query else "")
        status, head, data = call(method, target, token, body)
        if status in (401, 503):
            drop_seed_cache()
        if status == 401:  # our own token is stale; the visitor did nothing wrong
            self.fail(503, "Demo verisi şu an yenileniyor; birkaç dakika sonra yeniden dene.")
            return None
        return status, head, data

    def send_core_reply(self, path: str, status: int, head: dict, data: bytes) -> None:
        extra = {k: v for k, v in head.items() if k in PASS_HEADERS and k != "content-type"}
        ctype = head.get("content-type", "application/octet-stream")
        if path.startswith("files/") and status == 200:  # a file body is shown as text, never run or rendered
            ctype, extra["Content-Security-Policy"] = "text/plain; charset=utf-8", "sandbox"
        self.send_bytes(status, data, ctype, extra)

    def checked_body(self, persona: str, path: str, raw: bytes) -> bytes | None:
        """The body of a POST, rebuilt from fields that we accept. Anything else is refused."""
        if path.startswith("jobs/"):
            return b""  # cancel takes no body
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = None
        if not isinstance(obj, dict):
            self.fail(400, "JSON object required")
            return None
        if path == "ask":
            question = obj.get("question")
            book = obj.get("book")
            if not isinstance(question, str) or not 1 <= len(question.strip()) <= 1000:
                self.fail(400, "question must be 1 to 1000 characters")
                return None
            if book is not None and not (isinstance(book, list) and len(book) <= 10
                                         and all(isinstance(b, str) and re.fullmatch(SLUG, b) for b in book)):
                self.fail(400, "book must be a list of book slugs")
                return None
            clean = {"question": question.strip(), "background": True,  # a background job: no call waits for a model
                     "idempotency_key": f"demo-{uuid4().hex}"}  # finds the job again when the reply of Core is lost
            if book:
                clean["book"] = book
            return json.dumps(clean).encode()
        # POST notes: for the assistant only, and `allowed` has said so already; this is the second lock
        if persona != "asistan":
            self.fail(403, "this route is not part of the showcase")
            return None
        kind, text, origin = obj.get("kind"), obj.get("text"), obj.get("origin")
        if kind not in NOTE_KINDS or not isinstance(text, str) or not 1 <= len(text.strip()) <= 2000:
            self.fail(400, "kind and a text of 1 to 2000 characters are required")
            return None
        if origin is not None and origin not in NOTE_ORIGINS:
            self.fail(400, "unknown origin")
            return None
        if not NOTE_LIMIT.take():
            self.fail(429, "Şu an çok fazla not önerildi; biraz bekleyip yeniden dene.")
            return None
        clean = {"book": JOURNAL, "kind": kind, "text": text.strip()}
        if origin:
            clean["origin"] = origin
        return json.dumps(clean).encode()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    HELD_JOBS.start()  # before the port opens: the first model call should find the open jobs held
    if LOST_CALL_SECONDS > 0:
        hold_call_slots_of_the_last_server()
    server = Server(("0.0.0.0", PORT), Handler)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    log.info("serving %s on port %d, core at %s", BASE, PORT, CORE.geturl())
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
