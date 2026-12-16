"""HTTP API and Kütüphane MCP (M1e): one ASGI app, the same functions as the CLI.

- The caller is ONLY what a verified access token says (D50, AT-11): `Authorization: Bearer <jwt>`; no header can
  set or change the principal or the user acted for. Each request gets a fresh correlation id. A caller's own id
  (HTTP `X-Correlation-Id`, MCP `_meta["kutuphane/correlation-id"]`) is stored next to ours, and every response
  names both (#156); it never decides anything.
- Every content path is the authorization gate the library already uses (search, citations, files, answers).
- Errors are short and uniform (401/403/404/400/409/429/502); no stack traces or internals in responses.
- MCP: the SDK v2 `MCPServer`, stateless; it serves 2025-11-25 clients (with `initialize`) and 2026-07-28 clients
  (without) from one app (docs/24 §12.1). A long `ask_library` can run as a durable job (`jobs`, §12.2).
- MCP Skills (SEP-2640, #80): `skills/list`, `skills/get` and `skill://` reads (`skills.py`); the read tools put the
  handling labels under `_meta["kutuphane/handling"]` (`handling.py`).
"""
import contextlib
import contextvars
import dataclasses
import datetime
import functools
import hashlib
import logging
import os
import urllib.parse
import uuid
from typing import Annotated

import psycopg
import pydantic_core
from pydantic import Field, ValidationError
from mcp.server import CacheHint, MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.extension import Extension, MethodBinding
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.mcpserver import require_client_extension
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from mcp_types import (INTERNAL_ERROR, INVALID_PARAMS, CallToolResult, PaginatedRequestParams, RequestParams,
                       TextContent)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import (answers, authz, catalog, coderepo, confirm, db, feed, gate, handling, identity, ids, jobs, kstd,
               llmdap, notes, notesquery, outcomes, packages, quotes, retrieval, search, skills, snippets)
from . import health, passagemap
from .gate import Actor
from .ids import normalize_path

# Feature modules (docs/24 §16 P0). Each may define `register_mcp(mcp, deps)` (adds its MCP tools) and
# `http_routes(deps, endpoint) -> list[Route]` (its HTTP routes). They are called in this order, after the built-in
# tools and routes, so the tool list and the route table stay in a fixed order.
FEATURES: tuple = (notes, coderepo, notesquery, outcomes, confirm, packages)

log = logging.getLogger(__name__)
ENV = {"model": "KUTUPHANE_ANSWER_MODEL", "public_url": "KUTUPHANE_PUBLIC_URL"}  # the model: only with a provider
TEXT_TYPES = ("text/markdown", "text/plain")
NO_ANSWERS = "answers are not available: this install has no model gateway (LLMDAP); search is full text only"


class AnswersUnavailable(RuntimeError):
    """No LLMDAP bridge (the light install, #76): Core reaches no model, so it cannot answer."""


class BadRequest(ValueError):
    pass


class PassageNotFound(gate.NotFound):
    """`open_citation` found no such passage (missing, or another version or profile): one fixed text for all."""


PASSAGE_NOT_FOUND = "not found: copy the complete citation handle from a search_library hit, including #<n>"


def parse_citation(handle: str) -> search.Citation:
    """`book@ct_…/pf_…/path#ordinal`, parsed by the one passage-handle rule (`notes.parse_passage`)."""
    try:
        return notes.parse_passage(handle)
    except ValueError as e:
        raise BadRequest(str(e)) from None


# --- shared operations (HTTP and MCP call the same code) ---------------------------------------------------

def _run(dsn, fn):
    with db.connect(dsn) as conn:
        return fn(conn)


def _for_model(actor: Actor, model_reader: bool) -> bool:
    """MCP callers and agent principals put what they read into a model's context: that is AI input (kstd)."""
    return model_reader or actor.principal.startswith("agent:")


def _text(text, item, for_model: bool) -> dict:
    """The passage text, or None with a reason when its kstd rights do not allow AI input for this reader."""
    if for_model and not kstd.allows(item, "ai_input"):
        return {"text": None, "withheld": "rights do not allow AI input"}
    return {"text": text}


def _check_query(query) -> None:
    """The query limits, before any model call or the query cache (Astra review #12: search AND ask)."""
    try:
        search.check_query(query)
    except ValueError as exc:
        raise BadRequest(str(exc)) from None


def op_search(dsn, stages, actor: Actor, query: str, k: int, model_reader: bool = False,
              scope: search.Scope = search.Scope(), labels_out: dict | None = None,
              max_chars: int | None = None, retrieval_out: dict | None = None) -> list[dict]:
    """`labels_out`, if given, gets the handling labels of the hits (handling.py), from the same connection.
    `retrieval_out`, if given, gets what each model stage did (#136: `retrieval.Status.as_dict`).
    `max_chars` (#121): each delivered text becomes a snippet of at most that size, with `truncated`; the hits, their
    order and the gates do not change, and a withheld text stays withheld."""
    _check_query(query)
    snippets.check(max_chars)

    def go(conn):
        # G23: the records each passage repeats; the hits and those records in one final decision (Astra review #19)
        ranked, stage = retrieval.retrieved(conn, actor, query, k, stages, scope)
        if retrieval_out is not None:
            retrieval_out.update(stage.as_dict())
        hits, found = quotes.quoted(conn, actor, ranked, scope)
        rights, ai = kstd.Rights(conn, scope.context), _for_model(actor, model_reader)
        items = [rights.info(h.citation.book, h.citation.content_id, h.citation.path) for h in hits]
        texts = [_text(h.text, item, ai) for h, item in zip(hits, items)]
        if max_chars is not None:
            shown = [t for t in texts if t["text"] is not None]
            for t, (text, truncated) in zip(shown, snippets.cut(conn, query, [t["text"] for t in shown], max_chars)):
                t.update(text=text, truncated=truncated)
        out = [{"citation": h.citation.handle, "page": h.page, "line": h.line, "score": round(h.score, 4), **t,
                "item": item, "quoted_records": quotes.handles(found, h.citation)}
               for h, item, t in zip(hits, items, texts)]
        if labels_out is not None:
            cited = [h.citation for h in hits]
            labels_out.update(handling.labels(conn, [c.book for c in cited],
                                              [(c.book, c.content_id, c.path) for c in cited]))
        return out
    return _run(dsn, go)


def op_citation(dsn, actor: Actor, handle: str, model_reader: bool = False, context: dict | None = None,
                labels_out: dict | None = None) -> dict:
    """A passage handle, or a note reference with the optional context (docs/24 §9.4). `labels_out`: as op_search;
    a note's labels cover its journal and its `source_books`; only the readable ones are named (handling.py)."""
    if notesquery.is_note_ref(handle):
        def note(conn):
            readable: set = set()
            out = notesquery.open_note(conn, actor, for_model=_for_model(actor, model_reader), ref=handle,
                                       **(context or {}), readable_out=readable)
            if labels_out is not None:
                labels_out.update(handling.note_labels(conn, [out["citation"]], readable))
            return out
        return _run(dsn, note)

    def go(conn):
        cite = parse_citation(handle)
        try:
            hit = search.open_citation(conn, actor, cite)
        except gate.Erased:  # a reader of the book is told; guard raised it only after the right was decided
            raise
        except gate.NotFound:  # one text for every missing passage: it says nothing about why (#232)
            raise PassageNotFound from None
        c = hit.citation
        item = kstd.Rights(conn).info(c.book, c.content_id, c.path)
        if labels_out is not None:
            labels_out.update(handling.labels(conn, [c.book], [(c.book, c.content_id, c.path)]))
        key = (c.book, c.content_id, c.profile_id, c.path, c.ordinal)
        return {"citation": c.handle, "page": hit.page, "line": hit.line,
                **_text(hit.text, item, _for_model(actor, model_reader)),
                "item": item, "publication": catalog.publications(conn, [key[:3]]).get(key[:3]),  # #160
                "outcomes": outcomes.passage_counts(conn, c),
                **passagemap.resolve(conn, [key])[key].out()}  # #140: the passage in the current version
    return _run(dsn, go)


def _check_question(question) -> None:
    if not isinstance(question, str) or not question.strip():
        raise BadRequest("question is required")
    _check_query(question)


def op_ask(dsn, bridge, model: str, stages, actor: Actor, question: str, scope: search.Scope = search.Scope()) -> dict:
    _check_question(question)
    return _run(dsn, lambda c: answers.ask(c, bridge, actor, question, model=model, stages=stages, scope=scope))


def op_submit(dsn, actor: Actor, question: str, scope: search.Scope, idempotency_key) -> tuple[dict, bool]:
    """`ask_library(background=true)`: ({job_id, status}, created) at once (docs/24 §12.2)."""
    _check_question(question)
    return _run(dsn, lambda c: jobs.submit(c, actor, question, scope, idempotency_key))


def _flag(value) -> bool:
    """A query-string boolean: true/1 or false/0 (absent: false)."""
    if value in (None, "", "false", "0"):
        return False
    if value in ("true", "1"):
        return True
    raise BadRequest("current_only must be true or false")


def _shown_answer(out: dict, actor: Actor, model_reader: bool) -> dict:
    ai = _for_model(actor, model_reader)
    return {**out, "evidence": [{**e, **_text(e["text"], e["item"], ai)} for e in out["evidence"]]}


def op_reopen(dsn, actor: Actor, answer_id: str, model_reader: bool = False) -> dict:
    return _shown_answer(_run(dsn, lambda c: answers.reopen(c, actor, answer_id)), actor, model_reader)


def op_health(dsn, bridge, model: str | None, stages, actor: Actor) -> dict:
    """`GET /v1/health` (#141). Without the database nothing else can be checked (every model call is recorded)."""
    try:
        return _run(dsn, lambda c: health.check(c, actor, bridge, model, stages))
    except psycopg.OperationalError:
        return {"ok": False, **{name: None for name in health.DEPENDENCIES}, "db": False}


def op_job_status(dsn, actor: Actor, job_id: str) -> dict:
    return _run(dsn, lambda c: jobs.status(c, actor, job_id))


def op_job_result(dsn, actor: Actor, job_id: str, model_reader: bool = False) -> dict:
    """The `reopen_answer` of the job's answer, with the same text rules for model readers."""
    return _shown_answer(_run(dsn, lambda c: jobs.result(c, actor, job_id)), actor, model_reader)


def op_job_cancel(dsn, actor: Actor, job_id: str) -> dict:
    return _run(dsn, lambda c: jobs.cancel(c, actor, job_id))


def op_file(dsn, actor: Actor, book: str, content_id: str, path: str,
            model_reader: bool = False, labels_out: dict | None = None) -> tuple[bytes, str]:
    def go(conn):
        norm = normalize_path(path)
        rights = kstd.Rights(conn)
        # A file inside a skill folder stands for its whole skill (review #18, the rule of skills.py): a model
        # reader gets it only when kstd allows AI input for every file of the innermost skill that holds it.
        scope = catalog.skill_files(conn, book, content_id, norm) if _for_model(actor, model_reader) else []
        if not all(kstd.allows(rights.info(book, content_id, p), "ai_input") for p in scope):
            # Callers who may not read get the ordinary refusal; the rights refusal is only for readers.
            gate.check_many(conn, actor, {f"book:{book}": {"read"}}, action="model-read")
            raise gate.Denied(f"{norm}: its rights do not allow AI input")  # nothing is delivered
        data = gate.deliver_file(conn, actor, book, content_id, norm)
        entry = conn.execute("SELECT m.entry->>'media_type' FROM content_version c CROSS JOIN LATERAL "
                             "jsonb_array_elements(c.manifest) AS m(entry) WHERE c.book = %s AND c.id = %s "
                             "AND m.entry->>'path' = %s", (book, content_id, norm)).fetchone()
        if labels_out is not None:
            labels_out.update(handling.labels(conn, [book], [(book, content_id, norm)]))
        return data, entry[0] if entry else "application/octet-stream"
    return _run(dsn, go)


FILES_PAGE, MAX_FILES_PAGE = 100, 500


def _readable(verdict: authz.Allowed) -> set[str]:
    return {o.removeprefix("book:") for o in verdict.objects("read") if o.startswith("book:")}


def op_books(dsn, actor: Actor) -> list[dict]:
    """#159: the books and journals that the caller may read now; a book it may not read is never named. Decided
    before the read and again before delivery; one `list_books` event per listed book."""
    def go(conn):
        rows = catalog.books(conn, _readable(authz.allowed(conn, actor.principal, actor.on_behalf_of, ["read"])))
        final = authz.allowed(conn, actor.principal, actor.on_behalf_of, ["read"])
        out = [b for b in rows if b["book"] in _readable(final)]
        for b in out:
            obj = f"book:{b['book']}"
            gate.log_event(conn, actor, "list_books", obj, "read", final.decisions[obj]["read"],
                           final.policies.get(obj), b["content_id"], None)
        return out
    return _run(dsn, go)


def op_feed(dsn, actor: Actor, public_url: str, after: str | None, limit: int = feed.PAGE,
            selected: list[str] | None = None) -> bytes:
    """#293: one page of the publication feed (Atom) of the books that the caller may read now, or of the `selected`
    ones among them (at most feed.MAX_BOOKS in one feed). A book it may not read leaves no trace: no entry, and
    nothing in the cursor or the page size; selecting one is the same as selecting a missing book. Decided before
    the read and again before delivery: when the readable books changed in between, the request is refused (409,
    retry). One `read_feed` event per book of the feed, on every read (also an empty page or a 304)."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= feed.MAX_PAGE:
        raise BadRequest(f"limit must be an integer from 1 to {feed.MAX_PAGE}")
    if selected is not None and not (1 <= len(selected) <= feed.MAX_BOOKS
                                     and all(authz.OBJECT.match(f"book:{b}") for b in selected)):
        raise BadRequest(f"book must be 1 to {feed.MAX_BOOKS} book slugs")
    sent = {} if after is None else feed.parse_cursor(after)

    def go(conn):
        def scope(verdict):
            readable = _readable(verdict)
            return readable if selected is None else readable & set(selected)
        books = scope(authz.allowed(conn, actor.principal, actor.on_behalf_of, ["read"]))
        if len(books) > feed.MAX_BOOKS:  # the caller's own books: it can list them, so the count tells it nothing
            raise BadRequest(f"you may read more than {feed.MAX_BOOKS} books: "
                             f"select at most {feed.MAX_BOOKS} with book")
        state = {b: v for b, v in sent.items() if b in books}  # a book outside the feed takes no part
        page = catalog.publication_log(conn, books, state, limit)
        final = authz.allowed(conn, actor.principal, actor.on_behalf_of, ["read"])
        if scope(final) != books:
            raise search.SearchChanged("authorization changed during the request; retry")
        for book in sorted(books):
            obj = f"book:{book}"
            gate.log_event(conn, actor, "read_feed", obj, "read", final.decisions[obj]["read"],
                           final.policies.get(obj), None, None)
        if not books:  # the read is still recorded; it names no book
            gate.log_event(conn, actor, "read_feed", "feed", "read", authz.Decision(False, "no book in the feed"),
                           None, None, None)
        for p in page:
            state[p["book"]] = (datetime.datetime.fromisoformat(p["published_at"]), p["rank"])
        return feed.atom(page, limit, after, feed.cursor(state) if page else None, public_url, selected)
    return _run(dsn, go)


def op_book_files(dsn, actor: Actor, book: str, cursor: str | None = None, limit: int = FILES_PAGE) -> dict:
    """#159: a page of the files of the book's current version, with their kstd item information, behind the book
    gate of `read_document` (an unreadable book is refused as a missing one). `next_cursor`: the `cursor` of the
    next page, or None."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_FILES_PAGE:
        raise BadRequest(f"limit must be an integer from 1 to {MAX_FILES_PAGE}")
    if cursor is not None and not isinstance(cursor, str):
        raise BadRequest("cursor must be a string")

    def go(conn):
        def fetch():
            row = conn.execute("SELECT current_content, current_profile FROM book WHERE slug = %s",
                               (book,)).fetchone()
            if row is None or row[0] is None:  # a journal has notes, no files
                raise gate.NotFound(f"{book}: no content version")
            return row[0], row[1], catalog.files_page(conn, book, row[0], row[1], cursor, limit + 1)
        content_id, profile_id, page = gate.guard(conn, actor, f"book:{book}", ["read"], fetch, action="list_files",
                                                  content_of=lambda found: found[0])
        rights, key = kstd.Rights(conn), (book, content_id, profile_id)
        files = [{**f, "item": rights.info(book, content_id, f["path"])} for f in page[:limit]]
        return {"book": book, "content_id": content_id, "profile_id": profile_id,
                "publication": catalog.publications(conn, [key]).get(key), "files": files,
                "next_cursor": files[-1]["path"] if len(page) > limit else None}
    return _run(dsn, go)


# --- HTTP --------------------------------------------------------------------------------------------------

ERRORS = [  # order matters: subclasses first
    (identity.AuthenticationError, 401, "unauthenticated"),
    (search.SearchChanged, 409, "authorization changed during the request; retry"),
    (gate.Denied, 403, "forbidden"),
    (gate.Erased, 404, None),  # `not found: erased (er_…)`: its own text, only for a caller who may read
    (PassageNotFound, 404, PASSAGE_NOT_FOUND),
    (gate.NotFound, 404, "not found"),
    (AnswersUnavailable, 503, NO_ANSWERS),
    (llmdap.EgressError, 502, "model service unavailable or refused"),
    (ids.IdempotencyConflict, 409, None),
    (ids.LimitExceeded, 429, None),
    (ValueError, 400, None),  # BadRequest, query/k validation, path validation: message is safe and useful
]


def _classify(exc: Exception) -> tuple[int, str] | None:
    """(status, safe message) for expected errors; None for anything else (never shown to the caller)."""
    for kind, status, message in ERRORS:
        if isinstance(exc, kind):
            return status, message or str(exc)
    return None


def _safe_error(exc: Exception) -> str:
    """The short message a failed job stores: the HTTP error class text, never the exception's internals."""
    known = _classify(exc)
    return known[1] if known else "internal error"


def _background(background, idempotency_key) -> bool:
    if not isinstance(background, bool):
        raise BadRequest("background must be true or false")
    if idempotency_key is not None and not background:
        raise BadRequest("idempotency_key needs background: true")
    return background


def _error(exc: Exception) -> Response:
    known = _classify(exc)
    if known is None:
        raise exc
    status, message = known
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse({"error": message}, status_code=status, headers=headers)


# #156: the caller's id comes in under the name that carries ours out; theirs is echoed beside it.
CORRELATION_HEADER, CALLER_CORRELATION_HEADER = "X-Correlation-Id", "X-Caller-Correlation-Id"
CORRELATION_KEY, CALLER_CORRELATION_KEY = "kutuphane/correlation-id", "kutuphane/caller-correlation-id"


def trace_headers(actor: Actor) -> dict:
    caller = actor.caller_correlation_id
    return {CORRELATION_HEADER: actor.correlation_id, **({CALLER_CORRELATION_HEADER: caller} if caller else {})}



class SecurityHeaders:
    """Strict headers on every response. The UI renders model output as plain text and loads nothing external
    (Astra review #3): a CSP that only allows this origin makes that a property, not a convention."""
    HEADERS = [
        (b"content-security-policy", b"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                                     b"connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'self'; "
                                     b"frame-ancestors 'none'"),
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"no-referrer"),
        (b"x-frame-options", b"DENY"),
    ]

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                names = {k.lower() for k, _ in message.get("headers", [])}
                message["headers"] = list(message.get("headers", [])) + [h for h in self.HEADERS if h[0] not in names]
            await send(message)
        await self.app(scope, receive, send_with_headers)


@dataclasses.dataclass(frozen=True)
class Deps:
    """What the server gives a feature module: the configuration, and the MCP helpers every tool must use (the
    caller from the verified token, and the uniform errors)."""
    dsn: str
    bridge: llmdap.Bridge | None
    model: str | None
    stages: retrieval.Stages

    @staticmethod
    def mcp_actor() -> Actor:
        return _mcp_actor()

    @staticmethod
    def mcp_errors(tool):
        return _mcp_errors(tool)

    @staticmethod
    def handled(value, labels: dict, *, structured: bool = False) -> CallToolResult:
        return _handled(value, labels, structured=structured)


def create_app(*, dsn: str, verifier: identity.Verifier, bridge: llmdap.Bridge | None, model: str | None,
               public_url: str, ui_dir: str | None = None,
               stages: retrieval.Stages = retrieval.Stages(), features: tuple | None = None,
               job_workers: int = jobs.DEFAULT_WORKERS) -> Starlette:
    features = FEATURES if features is None else features
    deps = Deps(dsn, bridge, model, stages)

    def actor_of(request: Request) -> Actor:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            raise identity.AuthenticationError("bearer token required")
        # The channel is set here, never by the client; a malformed caller id is a 400 (Actor checks it).
        return dataclasses.replace(verifier.verify(token.strip()), channel="http",
                                   caller_correlation_id=request.headers.get(CORRELATION_HEADER))

    def endpoint(work):
        async def handler(request: Request) -> Response:
            actor = None
            try:
                actor = actor_of(request)
                response = await work(request, actor)
            except Exception as exc:  # mapped to a uniform status; unknown errors propagate (500, logged)
                response = _error(exc)
            if actor is not None:
                response.headers.update(trace_headers(actor))
            return response
        return handler

    async def h_search(request, actor):
        p = request.query_params
        try:
            k = int(p.get("k", search.DEFAULT_K))
        except ValueError:
            raise BadRequest("k must be an integer") from None
        try:
            max_chars = int(p["max_chars"]) if "max_chars" in p else None
        except ValueError:
            raise BadRequest("max_chars must be an integer") from None
        context = {k: p[k] for k in ("platform", "version") if k in p} or None
        scope = search.Scope.of(p.getlist("book"), p.get("path"), p.getlist("origin"), _flag(p.get("current_only")),
                                context, p.getlist("acceptance") or None)  # absent: no filter (an empty list is refused)
        stage: dict = {}
        results = await run_in_threadpool(op_search, dsn, stages, actor, p.get("q", ""), k, False, scope, None,
                                          max_chars, stage)
        return JSONResponse({"correlation_id": actor.correlation_id, "results": results, "retrieval": stage})

    async def h_citation(request, actor):
        q = request.query_params
        context = {k: q[k] for k in ("repo", "branch", "path", "commit", "platform", "version") if k in q}
        return JSONResponse(await run_in_threadpool(op_citation, dsn, actor, q.get("handle", ""), False, context))

    async def h_ask(request, actor):
        if bridge is None or not model:
            raise AnswersUnavailable()
        try:
            body = await request.json()
        except ValueError:
            raise BadRequest("JSON body required") from None
        if not isinstance(body, dict):
            raise BadRequest("JSON object required")
        scope = search.Scope.of(body.get("book"), body.get("path"), body.get("origin"), body.get("current_only", False),
                                body.get("context"), body.get("acceptance"))
        key = body.get("idempotency_key")
        if _background(body.get("background", False), key):
            job, created = await run_in_threadpool(op_submit, dsn, actor, body.get("question"), scope, key)
            return JSONResponse({**job, "correlation_id": actor.correlation_id}, status_code=202 if created else 200)
        result = await run_in_threadpool(op_ask, dsn, bridge, model, stages, actor, body.get("question"), scope)
        return JSONResponse({**result, "correlation_id": actor.correlation_id})

    async def h_answer(request, actor):
        return JSONResponse(await run_in_threadpool(op_reopen, dsn, actor, request.path_params["answer_id"]))

    async def h_job(request, actor):
        return JSONResponse(await run_in_threadpool(op_job_status, dsn, actor, request.path_params["job_id"]))

    async def h_job_result(request, actor):
        return JSONResponse(await run_in_threadpool(op_job_result, dsn, actor, request.path_params["job_id"]))

    async def h_job_cancel(request, actor):
        return JSONResponse(await run_in_threadpool(op_job_cancel, dsn, actor, request.path_params["job_id"]))

    async def h_file(request, actor):
        p = request.path_params
        data, media_type = await run_in_threadpool(op_file, dsn, actor, p["book"], p["content_id"], p["path"])
        return Response(data, media_type=media_type, headers={"X-Content-Type-Options": "nosniff",
                                                              "Content-Disposition": "attachment"})

    async def h_books(_request, actor):
        return JSONResponse({"books": await run_in_threadpool(op_books, dsn, actor)})

    async def h_book_files(request, actor):
        q = request.query_params
        try:
            limit = int(q.get("limit", FILES_PAGE))
        except ValueError:
            raise BadRequest("limit must be an integer") from None
        return JSONResponse(await run_in_threadpool(op_book_files, dsn, actor, request.path_params["book"],
                                                    q.get("cursor"), limit))

    async def h_feed(request, actor):
        q = request.query_params
        try:
            limit = int(q.get("limit", feed.PAGE))
        except ValueError:
            raise BadRequest("limit must be an integer") from None
        body = await run_in_threadpool(op_feed, dsn, actor, public_url, q.get("after"), limit,
                                       q.getlist("book") or None)
        # The ETag is a digest of what this caller sees: it changes with a new readable entry, never with another
        # reader's books. `private`: a shared cache must not give one reader's feed to another.
        headers = {"ETag": f'"{hashlib.sha256(body).hexdigest()[:32]}"', "Cache-Control": "private, no-cache"}
        sent = {t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",")}
        if headers["ETag"] in sent or "*" in sent:
            return Response(status_code=304, headers=headers)
        return Response(body, media_type="application/atom+xml", headers=headers)

    async def h_health(_request):
        return JSONResponse({"ok": True})

    async def h_dependencies(_request, actor):
        out = await run_in_threadpool(op_health, dsn, bridge, model, stages, actor)
        return JSONResponse(out, status_code=200 if out["ok"] else 503)

    async def h_whoami(_request, actor):
        return JSONResponse({"principal": actor.principal, "on_behalf_of": actor.on_behalf_of})

    mcp = build_mcp(dsn=dsn, verifier=verifier, bridge=bridge, model=model, public_url=public_url, stages=stages,
                    features=features)

    def run_ask(conn, actor, question, scope, check, commit) -> str:
        return answers.ask(conn, bridge, actor, question, model=model, stages=stages, scope=scope, check=check,
                           commit=commit)["id"]

    workers = jobs.Workers(dsn, run_ask, _safe_error, job_workers if bridge is not None and model else 0)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        async with mcp.session_manager.run():
            workers.start()
            try:
                yield
            finally:
                await run_in_threadpool(workers.stop)

    app = Starlette(routes=[
        Route("/healthz", h_health),
        Route("/v1/whoami", endpoint(h_whoami)),
        Route("/v1/health", endpoint(h_dependencies)),
        *([Mount("/ui", app=StaticFiles(directory=ui_dir, html=True))] if ui_dir else []),
        Route("/v1/search", endpoint(h_search)),
        Route("/v1/citation", endpoint(h_citation)),
        Route("/v1/ask", endpoint(h_ask), methods=["POST"]),
        Route("/v1/answers/{answer_id}", endpoint(h_answer)),
        Route("/v1/jobs/{job_id}", endpoint(h_job)),
        Route("/v1/jobs/{job_id}/result", endpoint(h_job_result)),
        Route("/v1/jobs/{job_id}/cancel", endpoint(h_job_cancel), methods=["POST"]),
        Route("/v1/files/{book}/{content_id}/{path:path}", endpoint(h_file)),
        Route("/v1/books", endpoint(h_books)),
        Route("/v1/books/{book}/files", endpoint(h_book_files)),
        Route("/v1/feed", endpoint(h_feed)),
        *(route for f in features if hasattr(f, "http_routes") for route in f.http_routes(deps, endpoint)),
        Mount("/", app=mcp_http_app(mcp, public_url)),  # serves /mcp and the protected-resource metadata
    ], lifespan=lifespan)
    app.add_middleware(SecurityHeaders)
    return app


# --- MCP ---------------------------------------------------------------------------------------------------

class _Verifier:
    """MCP adapter: the same JWT verification; the verified principal travels in the token's claims."""

    def __init__(self, verifier: identity.Verifier):
        self.verifier = verifier

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            actor = self.verifier.verify(token)
        except identity.AuthenticationError:
            return None
        return AccessToken(token=token, client_id="kutuphane-mcp", scopes=[], subject=actor.principal,
                           claims={"kutuphane_principal": actor.principal,
                                   "kutuphane_on_behalf_of": actor.on_behalf_of,
                                   "kutuphane_client_id": actor.client_id})


class _ClientCredentials(Extension):
    """Advertised in `server/discover` (docs/24 §12.4): headless clients get tokens by OAuth client credentials at
    the IdP. The resource server only verifies them; it stores no client secret."""
    identifier = "io.modelcontextprotocol/oauth-client-credentials"


class _ListSkillsParams(PaginatedRequestParams):
    pass


class _GetSkillParams(RequestParams):
    uri: str


def _method_error(exc: Exception) -> MCPError:
    """A JSON-RPC error with the same short messages as HTTP: an expected refusal or an unknown skill or file is
    -32602 (Invalid params, as SEP-2640 and `resources/read` use for what the server does not serve); anything else
    is logged and is `internal error`."""
    known = _classify(exc)
    if known is None:
        log.exception("MCP skills request failed")
        return MCPError(code=INTERNAL_ERROR, message="internal error")
    status, message = known
    return MCPError(code=INVALID_PARAMS if status < 500 else INTERNAL_ERROR, message=message)


def _cacheable(ctx) -> dict:
    """SEP-2549 list caching on 2026-07-28 (the entries are per caller and rights change: never reuse them)."""
    return {"ttlMs": 0, "cacheScope": "private"} if ctx.protocol_version in MODERN_PROTOCOL_VERSIONS else {}


class _Skills(Extension):
    """SEP-2640 (#80): `skills/list` and `skills/get` for a client that declares `io.modelcontextprotocol/skills`;
    the files are `skill://` resources (`_Server.read_resource`). The `extensions` capability is 2026-07-28 wire
    (the SDK drops it from a 2025-11-25 `initialize`, and a stateless server sees no `initialize` on the next
    request): on 2025-11-25 the capabilities are unknown, so the call itself is the client's declaration. The gate
    is the same on both versions (skills.py)."""
    identifier = skills.EXTENSION_ID

    def __init__(self, dsn: str):
        self.dsn = dsn

    def methods(self):
        return [MethodBinding("skills/list", _ListSkillsParams, self._list),
                MethodBinding("skills/get", _GetSkillParams, self._get)]

    @staticmethod
    def _declared(ctx) -> None:
        if ctx.session.client_capabilities is not None:
            require_client_extension(ctx, skills.EXTENSION_ID)

    async def _list(self, ctx, params: _ListSkillsParams) -> dict:
        self._declared(ctx)
        if params.cursor is not None:
            raise MCPError(code=INVALID_PARAMS, message="unknown cursor: skills/list has one page")
        try:
            actor = _mcp_actor()
            entries = await run_in_threadpool(_run, self.dsn, lambda c: skills.listing(c, actor))
        except Exception as exc:
            raise _method_error(exc) from None
        return {"skills": entries, **_cacheable(ctx)}

    async def _get(self, ctx, params: _GetSkillParams) -> dict:
        self._declared(ctx)
        try:
            actor = _mcp_actor()
            entry = await run_in_threadpool(_run, self.dsn, lambda c: skills.get(c, actor, params.uri))
        except Exception as exc:
            raise _method_error(exc) from None
        return {"skill": entry, **_cacheable(ctx)}


class _Server(MCPServer):
    """`resources/read` also reads `skill://` files (SEP-2640) through the skill gate, with the file's own media type
    and the handling labels in the content `_meta`. Every other URI goes to the SDK."""

    def __init__(self, *args, dsn: str, **kwargs):
        super().__init__(*args, **kwargs)
        self._dsn = dsn

    async def read_resource(self, uri, context=None):
        if not str(uri).startswith(f"{skills.SCHEME}://"):
            return await super().read_resource(uri, context)
        try:
            actor = _mcp_actor()
            data, media_type, labels = await run_in_threadpool(_run, self._dsn,
                                                               lambda c: skills.read(c, actor, str(uri)))
        except Exception as exc:
            raise _method_error(exc) from None
        content: str | bytes = data
        if skills.is_text(media_type):
            try:
                content = data.decode("utf-8")
            except UnicodeDecodeError:
                pass  # sent as a blob: the bytes, and so the digest, stay exact
        return [ReadResourceContents(content=content, mime_type=media_type, meta={handling.KEY: labels})]

    async def call_tool(self, name, arguments, context=None):
        """#200: arguments that do not match the input schema give one line per field (`book: Input should be a
        valid list`), not pydantic's report with the model name, the rejected values and a URL."""
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as exc:
            if isinstance(exc, UnexpectedToolError) or not isinstance(exc.__cause__, ValidationError):
                raise
            fields = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.__cause__.errors())
            raise ToolError(f"Error executing tool {name}: {fields}") from exc.__cause__


RETRIEVAL_KEY = "kutuphane/retrieval"  # #136: search_library's stage status in `_meta`, beside the handling labels


def _handled(value, labels: dict, *, structured: bool = False, meta: dict | None = None) -> CallToolResult:
    """The result the SDK makes of a tool's return value (one JSON text block per list item, or the text itself;
    `structuredContent` {"result": …} for a tool with an output schema), with the handling labels in `_meta` (#80)
    and any further `_meta` keys."""
    blocks = [TextContent(type="text", text=v if isinstance(v, str) else
                          pydantic_core.to_json(v, fallback=str, indent=2).decode())
              for v in (value if isinstance(value, list) else [value])]
    return CallToolResult(content=blocks, structured_content={"result": value} if structured else None,
                          _meta={handling.KEY: labels, **(meta or {})})


# docs/24 §12.1: the tool list is the same for every caller and changes only with a deployment.
CACHE_HINTS = {"tools/list": CacheHint(ttl_ms=300_000, scope="public"),
               "server/discover": CacheHint(ttl_ms=300_000, scope="public")}


def _mcp_errors(tool):
    """The same short, uniform errors as HTTP (Astra review #4): the SDK would otherwise send the exception text,
    internals included, to the client. Unexpected errors are logged here and reported generically."""
    @functools.wraps(tool)
    async def wrapper(*args, **kwargs):
        try:
            return await tool(*args, **kwargs)
        except Exception as exc:
            known = _classify(exc)
            if known is None:
                log.exception("MCP tool %s failed", tool.__name__)
            raise ToolError(known[1] if known else "internal error") from None
    return wrapper


# #156: (our id, the caller's id) of the MCP request being served; one id for every `_mcp_actor()` of it.
_TRACE: contextvars.ContextVar[tuple[str, str | None] | None] = contextvars.ContextVar("kutuphane_trace", default=None)
TRACED_METHODS = ("tools/call", "resources/read", "skills/list", "skills/get")  # the calls served for a caller


async def _trace(ctx, call_next):
    """MCP middleware: the caller's id from `_meta` (a malformed one is -32602, before anything runs), ours, and
    both in the result's `_meta`, error results included."""
    if ctx.method not in TRACED_METHODS:
        return await call_next(ctx)
    try:
        caller = gate.caller_id((ctx.meta or {}).get(CORRELATION_KEY))
    except ValueError as exc:
        raise MCPError(code=INVALID_PARAMS, message=f"_meta {CORRELATION_KEY}: {exc}") from None
    ours = uuid.uuid4().hex
    reset = _TRACE.set((ours, caller))
    try:
        result = await call_next(ctx)
    finally:
        _TRACE.reset(reset)
    trace = {CORRELATION_KEY: ours, **({CALLER_CORRELATION_KEY: caller} if caller else {})}
    return {**result, "_meta": {**result.get("_meta", {}), **trace}}


def _mcp_actor() -> Actor:
    token = get_access_token()
    if token is None or not token.claims:
        raise identity.AuthenticationError("no verified token")
    ours, caller = _TRACE.get() or (uuid.uuid4().hex, None)
    return Actor(token.claims["kutuphane_principal"], token.claims["kutuphane_on_behalf_of"],
                 correlation_id=ours, client_id=token.claims.get("kutuphane_client_id"), channel="mcp",
                 caller_correlation_id=caller)


def build_mcp(*, dsn: str, verifier: identity.Verifier, bridge, model, public_url: str,
              stages: retrieval.Stages = retrieval.Stages(), features: tuple | None = None) -> MCPServer:
    """The MCP server. Its tools are registered in a fixed order (built-ins, then features), so `tools/list` is
    stable. The list depends on the deployment only, never on the caller (#121: grants change during a session, and
    the list has public cache hints): without an answer provider it has no `ask_library` and no job tools. Each
    description names the grant the tool needs. The host app mounts `mcp_http_app` of it."""
    features = FEATURES if features is None else features
    auth = AuthSettings(issuer_url=verifier.issuer, resource_server_url=public_url,
                        validate_token_resource=False)  # our verifier checks `aud` itself
    if str(auth.issuer_url) != verifier.issuer:  # docs/24 §12.5: advertise exactly the issuer we verify
        raise RuntimeError(f"issuer {verifier.issuer!r} would be advertised as {str(auth.issuer_url)!r}: "
                           "write KUTUPHANE_OIDC_ISSUER exactly as the IdP's tokens carry it, in that normal form")
    mcp = _Server("kutuphane", dsn=dsn, token_verifier=_Verifier(verifier),
                  extensions=[_ClientCredentials(), _Skills(dsn)], cache_hints=CACHE_HINTS, auth=auth,
                  middleware=[_trace])

    @mcp.tool()
    @_mcp_errors
    async def search_library(query: str, k: int = search.DEFAULT_K, book: list[str] | None = None,
                             path: str | None = None, origin: list[str] | None = None,
                             current_only: bool = False, max_chars: int | None = None, context: dict | None = None,
                             acceptance: Annotated[list[str], Field(min_length=1)] | None = None
                             ) -> Annotated[CallToolResult, list[dict]]:
        """Search the books you may read now (needs read; agents also need activate for instruction passages).
        Results carry citation handles for open_citation. Optional filters narrow the evidence before ranking:
        `book` (slugs), `path` (prefix, e.g. "data/"), `origin` (kstd origins: human, assisted, model, tool, unknown),
        `acceptance` (how the book's current version was accepted: curator_passkey, operator_cli, consumer_attested, policy,
        none; notes are not filtered), `current_only` (kstd validity includes now), `context` ({platform, version}, e.g. {"platform": "vcenter",
        "version": "7.0.3"}: a file whose kstd applies_to the context contradicts is left out; `item.scope` says
        unbounded, match or needs_context). `max_chars` (80-4800) makes each text a snippet around the
        match with `truncated`; open_citation gives the full passage. Use it in agent loops. `_meta`
        "kutuphane/retrieval" says which model stages ran (embedding, translation, rerank: ok, failed, skipped)."""
        scope, labels, stage = search.Scope.of(book, path, origin, current_only, context, acceptance), {}, {}
        hits = await run_in_threadpool(op_search, dsn, stages, _mcp_actor(), query, k, True, scope, labels,
                                       max_chars, stage)
        return _handled(hits, labels, structured=True, meta={RETRIEVAL_KEY: stage})

    @mcp.tool()
    @_mcp_errors
    async def open_citation(handle: str, repo: str | None = None, branch: str | None = None,
                            path: str | None = None, commit: str | None = None, platform: str | None = None,
                            version: str | None = None) -> CallToolResult:
        """Open a citation handle: the exact passage of that version, if you may read it now (needs read on the
        book; agents also need activate for an instruction passage). A note reference (book@nt_…) gives the note,
        with `current` in the optional context (repo, branch, path, commit, platform, version)."""
        context = {"repo": repo, "branch": branch, "path": path, "commit": commit, "platform": platform,
                   "version": version}
        labels: dict = {}
        cited = await run_in_threadpool(op_citation, dsn, _mcp_actor(), handle, True, context, labels)
        return _handled(cited, labels)

    answering = bridge is not None and bool(model)  # the deployment has LLMDAP and an answer model
    if answering:
        @mcp.tool()
        @_mcp_errors
        async def ask_library(question: str, book: list[str] | None = None, path: str | None = None,
                              origin: list[str] | None = None, current_only: bool = False, background: bool = False,
                              idempotency_key: str | None = None, context: dict | None = None,
                              acceptance: Annotated[list[str], Field(min_length=1)] | None = None) -> dict:
            """Answer from the library with [n] citations, or status not_in_library (needs read on the books it
            uses). The optional filters are those of search_library. With `background: true` it returns {job_id,
            status: queued} at once: poll job_status, then job_result. An `idempotency_key` (8-128 characters) makes
            a retried submission return the same job. `retrieval` says which model stages of the search ran
            (embedding, translation, rerank: ok, failed, skipped)."""
            scope = search.Scope.of(book, path, origin, current_only, context, acceptance)
            if _background(background, idempotency_key):
                job, _created = await run_in_threadpool(op_submit, dsn, _mcp_actor(), question, scope,
                                                        idempotency_key)
                return job
            return await run_in_threadpool(op_ask, dsn, bridge, model, stages, _mcp_actor(), question, scope)

    @mcp.tool()
    @_mcp_errors
    async def reopen_answer(answer_id: str) -> dict:
        """Show your stored answer and its evidence again (needs read on its books now; no model call)."""
        return await run_in_threadpool(op_reopen, dsn, _mcp_actor(), answer_id, True)

    @mcp.tool()
    @_mcp_errors
    async def read_document(book: str, content_id: str, path: str) -> Annotated[CallToolResult, str]:
        """Read a text document of a specific version (needs read on the book; agent instructions need activate)."""
        labels = {}
        data, media_type = await run_in_threadpool(op_file, dsn, _mcp_actor(), book, content_id, path, True, labels)
        if media_type not in TEXT_TYPES:
            raise BadRequest("not a text document; use search_library and open_citation for its passages")
        return _handled(data.decode("utf-8"), labels, structured=True)

    @mcp.tool()
    @_mcp_errors
    async def list_books() -> list[dict]:
        """The books and journals you may read now (needs read; a book you may not read is not named): kind (book
        or journal), the current content_id and profile_id, and its publication (acceptance: kind, by, at,
        legacy; the channel ingest or import; for a package the issuer key and the sequence)."""
        return await run_in_threadpool(op_books, dsn, _mcp_actor())

    @mcp.tool()
    @_mcp_errors
    async def list_files(book: str, cursor: str | None = None, limit: int = FILES_PAGE) -> dict:
        """The files of a book's current version, a page at a time (needs read on the book): path, digest, size,
        passage count and the kstd item (license, ai_use, personal_data, origin, validity, applies_to). Pass
        `next_cursor` as `cursor` for the next page; read_document reads a text file."""
        return await run_in_threadpool(op_book_files, dsn, _mcp_actor(), book, cursor, limit)

    if answering:
        @mcp.tool()
        @_mcp_errors
        async def job_status(job_id: str) -> dict:
            """The state of your background ask_library job (no grant; your own jobs only): queued, running,
            succeeded, failed or cancelled."""
            return await run_in_threadpool(op_job_status, dsn, _mcp_actor(), job_id)

        @mcp.tool()
        @_mcp_errors
        async def job_result(job_id: str) -> dict:
            """The answer of your succeeded job, as reopen_answer shows it (needs read on its books now)."""
            return await run_in_threadpool(op_job_result, dsn, _mcp_actor(), job_id, True)

        @mcp.tool()
        @_mcp_errors
        async def job_cancel(job_id: str) -> dict:
            """Cancel your background job (no grant; your own jobs only): a queued job stops at once; a running one
            before its model call or its result."""
            return await run_in_threadpool(op_job_cancel, dsn, _mcp_actor(), job_id)

    deps = Deps(dsn, bridge, model, stages)
    for f in features:
        if hasattr(f, "register_mcp"):
            f.register_mcp(mcp, deps)
    return mcp


def mcp_http_app(mcp: MCPServer, public_url: str) -> Starlette:
    """/mcp and the protected-resource metadata: stateless (no `Mcp-Session-Id`; both protocol eras), and only for
    the public host and origin (DNS rebinding)."""
    public = urllib.parse.urlsplit(public_url)
    security = TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=[public.netloc],
                                         allowed_origins=[f"{public.scheme}://{public.netloc}"])
    return mcp.streamable_http_app(stateless_http=True, transport_security=security)


def app_from_env() -> Starlette:
    """uvicorn --factory kutuphane.server:app_from_env"""
    with_models = llmdap.provider_of(llmdap.ENV) == "openai" or bool(os.environ.get(llmdap.ENV["url"]))
    missing = [v for k, v in ENV.items() if not os.environ.get(v) and (k != "model" or with_models)]
    if missing:
        raise RuntimeError(f"server not configured: set {', '.join(missing)}")
    bridge = llmdap.Bridge.for_stage(llmdap.ENV) if with_models else None
    with db.connect(os.environ[db.DSN_ENV]) as conn:  # refuse to serve a schema the code does not match
        waiting = db.pending(conn)
    if waiting:
        raise RuntimeError(f"database needs migrations ({', '.join(waiting)}): run `kutuphane migrate`")
    ui_dir = os.environ.get("KUTUPHANE_UI_DIR") or None
    return create_app(dsn=os.environ[db.DSN_ENV], verifier=identity.Verifier.from_env(), bridge=bridge,
                      model=os.environ.get(ENV["model"]), public_url=os.environ[ENV["public_url"]], ui_dir=ui_dir,
                      stages=retrieval.Stages.from_env(), job_workers=jobs.workers_from_env())
