"""The way Kütüphane reaches a model (D3, D88): the LLMDAP bridge or, per stage, a direct OpenAI-compatible endpoint,
for chat and for embeddings (D17, #222). Stdlib HTTP, no SDKs.

Core authenticates as its own LLMDAP subject with a subject key (`GATEWAY_AUTH_MODE=subject-keys`, LLMDAP #228):
the credential names the subject, so no header can claim another one. The person served (the user, or the user an
agent acts for) travels as the `x-llmdap-for-subject` attribution label; who exactly called — agent included — is in
our own `model_call`, joined by the call id (AT-09). LLMDAP answers with its namespaced form of that id, which we
store. Every attempt is recorded in `model_call`, including failures.

The `openai` provider (D88 (2)) sends the same bodies to `<url>/v1/...` with the stage's API key as the bearer and no
`x-llmdap-*` header: that provider must not learn who asks. Our rights and egress checks run first for both
providers, and the declared class of the provider (`local` or `cloud`) feeds the egress check; a `cloud` provider
must be `https`. Rerank takes `POST <url>/v1/rerank` as the bundled model server, vLLM and TEI serve it.

A call that fails for a moment (the gateway is busy or restarts, the connection breaks) is sent again a few times, with
growing waits, inside one time limit (`_post`, #306). A refusal is final: it is never sent again.
"""
import contextlib
import contextvars
import http.client
import json
import logging
import math
import os
import random
import socket
import ssl
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from .gate import Actor

log = logging.getLogger(__name__)

ENV = {"url": "KUTUPHANE_LLMDAP_URL", "key": "KUTUPHANE_LLMDAP_KEY", "route": "KUTUPHANE_LLMDAP_ROUTE",
       "route_class": "KUTUPHANE_LLMDAP_ROUTE_CLASS", "provider": "KUTUPHANE_ANSWER_PROVIDER",
       "openai_url": "KUTUPHANE_ANSWER_OPENAI_URL", "openai_key": "KUTUPHANE_ANSWER_OPENAI_KEY",
       "openai_class": "KUTUPHANE_ANSWER_OPENAI_CLASS"}
EMBED_ENV = {"route": "KUTUPHANE_LLMDAP_EMBED_ROUTE", "route_class": "KUTUPHANE_LLMDAP_EMBED_ROUTE_CLASS",
             "model": "KUTUPHANE_EMBED_MODEL", "provider": "KUTUPHANE_EMBED_PROVIDER",
             "openai_url": "KUTUPHANE_EMBED_OPENAI_URL", "openai_key": "KUTUPHANE_EMBED_OPENAI_KEY",
             "openai_class": "KUTUPHANE_EMBED_OPENAI_CLASS"}
RERANK_ENV = {"route": "KUTUPHANE_LLMDAP_RERANK_ROUTE", "route_class": "KUTUPHANE_LLMDAP_RERANK_ROUTE_CLASS",
              "model": "KUTUPHANE_RERANK_MODEL", "provider": "KUTUPHANE_RERANK_PROVIDER",
              "openai_url": "KUTUPHANE_RERANK_OPENAI_URL", "openai_key": "KUTUPHANE_RERANK_OPENAI_KEY",
              "openai_class": "KUTUPHANE_RERANK_OPENAI_CLASS"}
TIMEOUT_SECONDS = 120      # one call, with all its attempts and the waits between them
ATTEMPTS = 4               # at most, the first one included
REFUSED_ATTEMPTS = 2       # nobody listens: the gateway is down, not busy. One more try covers a quick restart
WAIT_SECONDS = 1.0         # before the second attempt; doubled for each further one, plus or minus a quarter
# A search or a note has a result also without these calls, and a person or an agent waits for it: only a quick retry.
# A background job has time: there they get all the attempts.
OPTIONAL_PURPOSES = frozenset({"search", "translate", "rerank", "note"})
OPTIONAL_ATTEMPTS = 2
OPTIONAL_RETRY_SECONDS = 5.0  # the second attempt ends at the latest this long after the start of the call
TRANSIENT_STATUS = frozenset({429, 502, 503, 504})
# refused, lost, cut off; not every ssl.SSLError: a bad certificate is final
TRANSIENT_ERRORS = (ConnectionError, TimeoutError, http.client.IncompleteRead, ssl.SSLEOFError)
CHAT_PATH = "/v1/chat/completions"  # openai schema on the bridge route
EMBED_PATH = "/v1/embeddings"       # openai schema on an LLMDAP `surface: "embeddings"` route
RERANK_PATH = "/v1/rerank"  # Jina/Cohere-style: an LLMDAP `surface: "rerank"` route (#236) or a direct endpoint
# #165: every call names one of these as `x-llmdap-purpose`, so one shared LLMDAP chain (D76) tells our calls apart.
# The product is the LLMDAP subject (`svc-kutuphane`), so the names carry no product prefix.
PURPOSES = ("answer", "search", "index", "translate", "rerank", "note", "decide", "health")


class EgressError(RuntimeError):
    pass


class PolicyRefused(EgressError):
    """Our own egress check refused the call: nothing was sent, and a retry would be refused the same way."""


class Transient(EgressError):
    """An attempt failed in a way that can pass. `after`: the seconds that the gateway asked us to wait, or None."""

    def __init__(self, message: str, *, after: float | None = None, refused: bool = False):
        super().__init__(message)
        self.after, self.refused = after, refused


NOT_SENT_POLICY = "not_sent:egress_policy"      # refused by our own egress check; never left the host
NOT_SENT_UNREACHABLE = "not_sent:unreachable"   # connection refused; nothing was transmitted


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: they would carry our credential (LLMDAP key or provider API key) to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _Request(urllib.request.Request):
    """A request that another thread can stop: `abort` ends its connection, so a TLS handshake, a write or a read that
    waits returns at once. `link` is a second handle of the TCP connection: TLS takes over the first one."""
    link: socket.socket | None = None
    aborted = False

    def opened(self, sock: socket.socket) -> None:
        if self.link is None:
            self.link = sock.dup()
            if self.aborted:  # the time ended during the connect
                self.abort()

    def abort(self) -> None:
        self.aborted = True
        if self.link is not None:
            with contextlib.suppress(OSError):  # the connection has ended already
                self.link.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        if self.link is not None:
            self.link.close()


class _Abortable:
    """For a urllib handler: a connection tells its `_Request` as soon as its TCP socket is open. Another request
    (deploy/llmdap_contract.py) goes through as it is."""

    def do_open(self, http_class, req, **kw):
        if not isinstance(req, _Request):
            return super().do_open(http_class, req, **kw)
        class Connection(http_class):
            _socket = None

            @property
            def sock(self):
                return self._socket

            @sock.setter
            def sock(self, value):
                self._socket = value
                if value is not None:
                    req.opened(value)
        return super().do_open(Connection, req, **kw)


class _HTTPHandler(_Abortable, urllib.request.HTTPHandler):
    pass


class _HTTPSHandler(_Abortable, urllib.request.HTTPSHandler):
    pass


_OPENER = urllib.request.build_opener(_NoRedirect, _HTTPHandler, _HTTPSHandler)


ROUTE_CLASSES = ("local", "cloud")
PROVIDERS = ("llmdap", "openai")
DIRECT_ROUTE_PREFIX = "openai:"  # `model_call.route` of a direct call; an LLMDAP route name has no colon
# G13: never a default. `local` skips the egress check (_check_egress), so a default would turn a cloud route the
# operator did not declare into one that gets `local_only` text. deploy/compose.full.yaml sets `local` for its own
# LLMDAP; the CLI on the host reads no compose file, so it stops and names the setting.
ROUTE_CLASS_HINT = ("local or cloud: does the route keep the data on premises? deploy/compose.full.yaml sets local "
                    "for its own LLMDAP; outside compose there is no default")
PROVIDER_CLASS_HINT = "local or cloud: does the provider keep the data on premises? there is no default"


def provider_of(env: dict) -> str:
    """The provider of one model stage: `llmdap` unless its setting says `openai` (unset or empty is `llmdap`).
    Any other value stops start-up."""
    name = env["provider"]
    value = os.environ.get(name) or "llmdap"
    if value not in PROVIDERS:
        raise RuntimeError(f"{name} must be {' or '.join(PROVIDERS)}")
    return value


@dataclass(frozen=True)
class Bridge:
    url: str
    route: str
    key: str = field(repr=False)  # the LLMDAP subject key or the provider's API key; only the Authorization bearer
    route_class: str  # operator-declared: does this route keep data on premises ("local") or not ("cloud")?
    provider: str = "llmdap"

    @classmethod
    def from_env(cls, route_env: str = ENV["route"], class_env: str = ENV["route_class"]) -> "Bridge":
        missing = [v for v in (ENV["url"], ENV["key"], route_env, class_env) if not os.environ.get(v)]
        if missing:
            hint = f" ({class_env}: {ROUTE_CLASS_HINT})" if class_env in missing else ""
            raise RuntimeError(f"LLMDAP not configured: set {', '.join(missing)}{hint}")
        if os.environ[class_env] not in ROUTE_CLASSES:
            raise RuntimeError(f"{class_env} must be {' or '.join(ROUTE_CLASSES)}")
        return cls(os.environ[ENV["url"]].rstrip("/"), os.environ[route_env], os.environ[ENV["key"]],
                   os.environ[class_env])

    @classmethod
    def openai_from_env(cls, env: dict) -> "Bridge":
        """The direct provider of one stage: URL, API key and class are all required, the class has no default."""
        names = (env["openai_url"], env["openai_key"], env["openai_class"])
        missing = [v for v in names if not os.environ.get(v)]
        if missing:
            hint = f" ({env['openai_class']}: {PROVIDER_CLASS_HINT})" if env["openai_class"] in missing else ""
            raise RuntimeError(f"OpenAI provider not configured: set {', '.join(missing)}{hint}")
        if os.environ[env["openai_class"]] not in ROUTE_CLASSES:
            raise RuntimeError(f"{env['openai_class']} must be {' or '.join(ROUTE_CLASSES)}")
        url = os.environ[env["openai_url"]].rstrip("/")
        if os.environ[env["openai_class"]] == "cloud" and urllib.parse.urlsplit(url).scheme != "https":
            raise RuntimeError(f"{env['openai_url']} must be https when {env['openai_class']} is cloud")
        host = urllib.parse.urlsplit(url).netloc.rpartition("@")[2]
        return cls(url, DIRECT_ROUTE_PREFIX + host, os.environ[env["openai_key"]], os.environ[env["openai_class"]],
                   "openai")

    @classmethod
    def for_stage(cls, env: dict) -> "Bridge":
        """The bridge of one model stage (ENV: answer, EMBED_ENV, RERANK_ENV) by its provider setting."""
        if provider_of(env) == "openai":
            return cls.openai_from_env(env)
        return cls.from_env(env["route"], env["route_class"])

    @property
    def label(self) -> str:
        return "LLMDAP" if self.provider == "llmdap" else "OpenAI provider"

    def __post_init__(self):
        if self.provider not in PROVIDERS:
            raise RuntimeError(f"model provider must be one of {', '.join(PROVIDERS)}")
        parts = urllib.parse.urlsplit(self.url)
        if parts.scheme not in ("http", "https") or (self.provider == "openai" and not parts.hostname):
            raise RuntimeError(f"{self.label} url must be http(s)")
        if self.provider == "llmdap" and not self.route.replace("-", "").replace("_", "").isalnum():
            raise RuntimeError("LLMDAP route must be a plain name")
        if self.route_class not in ROUTE_CLASSES:
            raise RuntimeError(f"{self.label} route class must be one of {', '.join(ROUTE_CLASSES)}")
        if self.provider == "openai" and self.route_class == "cloud" and parts.scheme != "https":
            raise ValueError("a cloud OpenAI provider must use an https url: its key and the text must not cross "
                             "the network in clear")


@dataclass(frozen=True)
class Routed:
    """A model behind one LLMDAP route or one direct provider: the embedder (vectors are stored with its name) or the
    reranker."""
    bridge: Bridge
    model: str  # the route's pinned model, as LLMDAP serves it; for a direct provider, the model name it takes

    @classmethod
    def from_env(cls, env: dict) -> "Routed | None":
        """None when the stage is not configured: search then works without it. A stage whose provider is `openai`
        is always configured, so a missing setting stops start-up."""
        provider = provider_of(env)
        if provider == "llmdap" and not os.environ.get(env["route"]):
            return None
        if not os.environ.get(env["model"]):
            raise RuntimeError(f"{'LLMDAP route' if provider == 'llmdap' else 'OpenAI provider'} not configured: "
                               f"set {env['model']}")
        return cls(Bridge.for_stage(env), os.environ[env["model"]])


def _record(conn, actor: Actor, bridge: Bridge, call_id: str, model: str, books, status, derived, error) -> None:
    conn.execute("INSERT INTO model_call (correlation_id, caller_correlation_id, call_id, derived_correlation_id, "
                 "principal, on_behalf_of, route, model, http_status, error, source_books) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (actor.correlation_id, actor.caller_correlation_id, call_id, derived, actor.principal,
                  actor.on_behalf_of, bridge.route, model, status, error, list(books)))


def _check_egress(conn, bridge: Bridge, books: list[str]) -> None:
    """Content of a `local_only` book never goes to a cloud route (E5 egress, D24). Policies are read now."""
    if bridge.route_class == "local" or not books:
        return
    rows = conn.execute("SELECT b.slug, p.doc->>'egress' FROM book b JOIN policy_version p ON p.id = b.current_policy "
                        "WHERE b.slug = ANY(%s)", (list(books),)).fetchall()
    known = {slug: egress for slug, egress in rows}
    blocked = sorted(b for b in books if known.get(b) != "cloud_ok")  # unknown books are blocked too
    if blocked:
        raise PolicyRefused(f"egress policy forbids sending {', '.join(blocked)} to cloud route {bridge.route}")


_before_retry: contextvars.ContextVar = contextvars.ContextVar("before_retry", default=None)


@contextlib.contextmanager
def before_retry(check):
    """For a background job. While it is open, `check()` runs before each further attempt of a call in this thread; it
    raises to stop the call, when the job was cancelled or its lease ended. Nobody waits on the line for a job, so its
    optional calls get all the attempts too (see `_post`)."""
    token = _before_retry.set(check)
    try:
        yield
    finally:
        _before_retry.reset(token)


def _retry_after(headers) -> float | None:
    """The seconds of a `Retry-After` header (a number or a date); None when there is none or it is not valid."""
    value = (headers.get("retry-after") or "").strip() if headers else ""
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _post(conn, bridge: Bridge, actor: Actor, path: str, body: dict, *, model: str, source_books: list[str],
          purpose: str, attempts: int = ATTEMPTS) -> dict:
    """One governed call: at most `attempts` attempts (`_attempt`) in TIMEOUT_SECONDS. Only a failure that can pass is
    tried again. The wait grows and is never shorter than the gateway asks; a wait that does not fit in the time left
    ends the call. An attempt that ran into that limit is the last one. An optional call outside a background job gets
    OPTIONAL_ATTEMPTS, and the second one ends inside OPTIONAL_RETRY_SECONDS."""
    if purpose not in PURPOSES:
        raise ValueError(f"LLMDAP purpose must be one of {', '.join(PURPOSES)}")
    start = time.monotonic()
    deadline = retry_deadline = start + TIMEOUT_SECONDS
    if purpose in OPTIONAL_PURPOSES and _before_retry.get() is None:
        attempts, retry_deadline = min(attempts, OPTIONAL_ATTEMPTS), start + OPTIONAL_RETRY_SECONDS
    attempt = 1
    while True:
        try:
            return _attempt(conn, bridge, actor, path, body, model=model, source_books=source_books, purpose=purpose,
                            deadline=deadline)
        except Transient as exc:
            failure = exc
            wait = max(WAIT_SECONDS * 2 ** (attempt - 1) * random.uniform(0.75, 1.25), exc.after or 0.0)
            limit = min(attempts, REFUSED_ATTEMPTS) if exc.refused else attempts
            if attempt >= limit or time.monotonic() + wait >= retry_deadline:
                raise
            log.warning("%s; attempt %d of %d in %.1f s", exc, attempt + 1, limit, wait)
        time.sleep(wait)
        if (check := _before_retry.get()) is not None:
            check()
        deadline = retry_deadline
        if time.monotonic() >= deadline:  # the wait or the check took longer than planned
            raise failure
        attempt += 1


class _Exchange:
    """One request and its whole answer before a deadline. A socket timeout is for one read only, so an answer that
    comes slowly (its headers or its body) could take for ever. The request runs in its own thread, and we wait for
    it until the deadline; then its connection is closed, which ends the thread. `head` is readable also when the
    body fails."""

    def __init__(self, request: _Request):
        self.request = request
        self.status = self.headers = self.body = self.error = None  # written by the thread
        self.head = (None, None)  # the status and the headers as they were when the exchange ended

    def _run(self, timeout: float) -> None:
        try:
            with _OPENER.open(self.request, timeout=timeout) as resp:
                self.headers, self.status = resp.headers, resp.status
                self.body = resp.read()
        except Exception as exc:  # raised again in the thread of the caller
            self.error = exc
        finally:
            self.request.close()

    def finish(self, deadline: float) -> bytes:
        left = deadline - time.monotonic()
        if left <= 0:  # for example the egress check was slow: nothing is sent
            raise TimeoutError
        thread = threading.Thread(target=self._run, args=(left,), name="model-call", daemon=True)
        thread.start()
        thread.join(left)
        if thread.is_alive():
            self.head = (self.status, self.headers)  # before the abort: it makes a half answer look complete
            self.request.abort()
            raise TimeoutError
        self.head = (self.status, self.headers)
        if self.error is not None:
            raise self.error
        return self.body


def _attempt(conn, bridge: Bridge, actor: Actor, path: str, body: dict, *, model: str, source_books: list[str],
             purpose: str, deadline: float) -> dict:
    """Our egress check, then the bridge; every attempt lands in `model_call`. The call id starts with the caller's
    correlation id when there is one (#156), so the shared LLMDAP chain holds it too."""
    call_id = ".".join(filter(None, (actor.caller_correlation_id, actor.correlation_id, uuid.uuid4().hex[:12])))
    try:
        _check_egress(conn, bridge, source_books)
    except EgressError as exc:
        _record(conn, actor, bridge, call_id, model, source_books, None, None, NOT_SENT_POLICY)
        raise exc from None
    headers = {"content-type": "application/json", "authorization": f"Bearer {bridge.key}"}
    direct = bridge.provider == "openai"
    if not direct:
        headers |= {"x-llmdap-correlation-id": call_id, "x-llmdap-for-subject": actor.on_behalf_of or actor.principal,
                    "x-llmdap-purpose": purpose}
    request = _Request(f"{bridge.url}{path}" if direct else f"{bridge.url}/bridge/{bridge.route}{path}",
                       data=json.dumps(body).encode(), headers=headers, method="POST")
    exchange = _Exchange(request)

    def head() -> tuple:
        """The status and the derived id of the answer, as far as it came."""
        status, headers = exchange.head
        return status, headers.get("x-llmdap-correlation-id-derived") if status is not None and not direct else None
    try:
        payload = json.loads(exchange.finish(deadline))
    except urllib.error.HTTPError as exc:
        derived = exc.headers.get("x-llmdap-correlation-id-derived") if exc.headers and not direct else None
        _record(conn, actor, bridge, call_id, model, source_books, exc.code, derived, f"http {exc.code}")
        if exc.code in TRANSIENT_STATUS:
            raise Transient(f"{bridge.label} refused the call (HTTP {exc.code})",
                            after=_retry_after(exc.headers)) from None
        raise EgressError(f"{bridge.label} refused the call (HTTP {exc.code})") from None
    except (OSError, http.client.HTTPException, ValueError) as exc:  # network, truncated body, invalid JSON
        # Only a refused connection proves nothing was sent; anything later is uncertain (the model may have acted).
        status, derived = head()
        reason = getattr(exc, "reason", exc)
        error = NOT_SENT_UNREACHABLE if isinstance(reason, ConnectionRefusedError) and status is None \
            else f"uncertain:{type(exc).__name__}"
        _record(conn, actor, bridge, call_id, model, source_books, status, derived, error)
        if isinstance(reason, TRANSIENT_ERRORS):
            raise Transient(f"{bridge.label} unreachable or invalid answer: {type(exc).__name__}",
                            refused=error == NOT_SENT_UNREACHABLE) from None
        raise EgressError(f"{bridge.label} unreachable or invalid answer: {type(exc).__name__}") from None
    status, derived = head()
    _record(conn, actor, bridge, call_id, model, source_books, status, derived, None)
    return payload


def chat(conn, bridge: Bridge, actor: Actor, *, model: str, messages: list[dict], source_books: list[str],
         purpose: str, options: dict | None = None, attempts: int = ATTEMPTS) -> dict:
    """`source_books`: every book whose content is in `messages` (may be empty). Required, so no caller forgets.
    `options`: more request fields (for example `temperature`); they never replace the model or the messages."""
    return _post(conn, bridge, actor, CHAT_PATH, {**(options or {}), "model": model, "messages": messages,
                                                  "stream": False},
                 model=model, source_books=source_books, purpose=purpose, attempts=attempts)


def embed(conn, embedder: Routed, actor: Actor, texts: list[str], *, source_books: list[str],
          purpose: str, attempts: int = ATTEMPTS) -> list[list[float]]:
    """Vectors in input order. `source_books` as for chat: book content is subject to the same egress policy."""
    payload = _post(conn, embedder.bridge, actor, EMBED_PATH, {"model": embedder.model, "input": texts},
                    model=embedder.model, source_books=source_books, purpose=purpose, attempts=attempts)
    try:
        rows = sorted(payload["data"], key=lambda d: d["index"])
        indexes = [d["index"] for d in rows]
        vectors = [[float(x) for x in d["embedding"]] for d in rows]
    except (KeyError, TypeError, ValueError):
        raise EgressError("embeddings answer is not data[].embedding") from None
    if indexes != list(range(len(texts))) or len({len(v) for v in vectors}) != 1:
        raise EgressError("embeddings answer does not match the input")  # a vector must never land on another chunk
    if not all(math.isfinite(x) for v in vectors for x in v) or not all(any(v) for v in vectors):
        raise EgressError("embeddings answer has empty, zero or non-finite vectors")
    return vectors


def rerank(conn, reranker: Routed, actor: Actor, query: str, documents: list[str], *, source_books: list[str],
           purpose: str, attempts: int = ATTEMPTS) -> list[float]:
    """Relevance scores in input order. Every document must come back exactly once with a finite score."""
    payload = _post(conn, reranker.bridge, actor, RERANK_PATH,
                    {"model": reranker.model, "query": query, "documents": documents, "top_n": len(documents)},
                    model=reranker.model, source_books=source_books, purpose=purpose, attempts=attempts)
    try:
        pairs = [(r["index"], float(r["relevance_score"])) for r in payload["results"]]
    except (KeyError, TypeError, ValueError):
        raise EgressError("rerank answer is not results[].relevance_score") from None
    if sorted(i for i, _ in pairs) != list(range(len(documents))) or not all(type(i) is int for i, _ in pairs):
        raise EgressError("rerank answer does not match the documents")  # a score must never land on another passage
    if not all(math.isfinite(score) for _, score in pairs):
        raise EgressError("rerank answer has non-finite scores")
    return [score for _, score in sorted(pairs)]
