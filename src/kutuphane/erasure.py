"""Legal erasure (D89, #271): the plan of an erasure, its run and the check of its record.

A person orders an erasure (`--by user:…`) and must hold `curate` on every book it touches. The plan lists what an
erasure would remove (counts, digests, ids, `(book, version, path)`), never content. Its digest is the hash of the
canonical plan; `run` (S3) recomputes the plan under the erasure lock and stops when the digest differs.

The record of an erasure is chained: hash = sha256(prev || canonical body), signed with the installation key
(`signing.py`, the key of the packages). `verify` walks it.
"""
import hashlib
import io
import json
import os
import re
import stat
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from . import agentfiles, authz, ids, signing

GENESIS = bytes(32)
BASES = ("kvkk_m7", "gdpr_17", "court_order", "contract", "other")
FILE_SCOPE = re.compile(r"^(?P<book>[^/@]+)/(?P<path>.+)@(?P<content>[^@/]+)\Z")
VERSION_SCOPE = re.compile(r"^(?P<book>[^/@]+)@(?P<content>[^@/]+)\Z")
SHA256 = re.compile(r"^[0-9a-f]{64}\Z")
# One text for a missing right and for a digest or an answer that does not exist: the caller cannot tell the two apart.
REFUSED = ("refused: --by must hold curate on every book this erasure touches, and every named digest and answer "
           "must exist; nothing was planned")


# --- the record -----------------------------------------------------------------------------------------------

def body(at, ordered_by: str, basis: str, request_ref: str, items: list[dict], summary: dict) -> dict:
    """What a record hashes. `items`: [{kind, ref, sha256 (hex or None)}]; the order is fixed here."""
    stamp = at.astimezone(timezone.utc).isoformat(timespec="microseconds")
    return {"v": 1, "at": stamp, "ordered_by": ordered_by, "basis": basis, "request_ref": request_ref,
            "items": sorted(items, key=lambda i: (i["kind"], i["ref"])), "summary": summary}


def record_hash(prev: bytes, record_body: dict) -> bytes:
    return hashlib.sha256(prev + ids.canonical(record_body)).digest()


def seal(prev: bytes, record_body: dict, key) -> dict:
    """hash, id, signer and signature of a record that follows `prev`, signed with an Ed25519 private key."""
    digest = record_hash(prev, record_body)
    return {"prev": prev, "hash": digest, "id": "er_" + digest.hex(), "signer": signing.fingerprint(key.public_key()),
            "signature": key.sign(digest)}


def verify(conn, public=None, external: list[dict] | None = None) -> dict:
    """Walk the chain by `seq`: link, hash, id and (with `public`, an Ed25519 public key) the signature of each
    record. {ok, records, signatures, first_bad_seq, problem}. Without a key the signatures are not checked.
    `external`: the records of a copy kept outside the database, in file order (`external_records`). Every one must be
    in the chain, once, in chain order, and equal to the record of the chain; else a tail (or a record) was cut or
    the copy was changed: a chain cut at its end is still a valid chain. One snapshot: a record that is written while
    this runs is not half seen."""
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        result = _walk(conn, public)
        if external is not None:
            if not result["ok"]:
                result["external"] = "not checked"
            elif problem := _external_problem(conn, external):
                result.update(ok=False, external="bad", problem=problem)
            else:
                result["external"] = "ok"
        return result


def _same(a: dict, b: dict) -> bool:
    """Equal as canonical JSON, which is what the hash covers: in Python `1 == True`, in the record they differ."""
    return ids.canonical(a) == ids.canonical(b)


def _external_problem(conn, external: list[dict]) -> str | None:
    listed = [r.get("id") for r in external]
    seqs = dict(conn.execute("SELECT id, seq FROM erasure WHERE id = ANY(%s)", (listed,)).fetchall())
    for rid in listed:
        if rid not in seqs:
            return (f"tail: record {rid} of the external copy is not in the chain; records were removed, or this "
                    "database is from before them")
    if [seqs[r] for r in listed] != sorted(seqs[r] for r in listed) or len(set(listed)) != len(listed):
        return "order: the external copy does not list the records once each, in the order of the chain"
    for record in external:
        if not _same(record, record_line(conn, record["id"])):
            return f"content: record {record['id']} of the external copy differs from the record of the chain"
    return None


def _walk(conn, public) -> dict:
    items: dict[int, list[dict]] = {}
    for seq, kind, ref, sha in conn.execute("SELECT erasure, kind, ref, sha256 FROM erasure_item"):
        items.setdefault(seq, []).append({"kind": kind, "ref": ref, "sha256": sha.hex() if sha else None})
    prev, count = GENESIS, 0
    result = {"ok": True, "records": 0, "signatures": "checked" if public else "not checked (no signing key)",
              "first_bad_seq": None, "problem": None}
    for seq, rid, at, by, basis, ref, summary, row_prev, row_hash, signer, signature in conn.execute(
            "SELECT seq, id, at, ordered_by, basis, request_ref, summary, prev, hash, signer, signature "
            "FROM erasure ORDER BY seq"):
        count += 1
        row_prev, row_hash, signature = bytes(row_prev), bytes(row_hash), bytes(signature)
        problem = None
        if row_prev != prev:
            problem = "chain: prev does not match the record before"
        elif row_hash != record_hash(row_prev, body(at, by, basis, ref, items.get(seq, []), summary)):
            problem = "hash: the record does not give its hash"
        elif rid != "er_" + row_hash.hex():
            problem = "id: the id does not give the hash"
        elif public is not None and (signer != signing.fingerprint(public)
                                     or not signing.verify(signing.raw_public(public), signature, row_hash)):
            problem = "signature: not signed by the installation key"
        if problem:
            result.update(ok=False, first_bad_seq=seq, problem=problem)
            break
        prev = row_hash
    result["records"] = count
    return result


# --- the plan -------------------------------------------------------------------------------------------------

_AFFECTED = """
SELECT DISTINCT cv.book, cv.id, e->>'path'
  FROM content_version cv CROSS JOIN LATERAL jsonb_array_elements(cv.manifest) e
 WHERE e->>'sha256' = ANY(%s)
 ORDER BY 1, 2, 3
"""
# `affected` rows (book, content_id, path) come from the caller as three arrays.
_AFFECTED_CTE = "affected AS (SELECT * FROM unnest(%(b)s::text[], %(c)s::text[], %(p)s::text[]) AS a(book, content_id, path))"
_WITH_AFFECTED = "WITH " + _AFFECTED_CTE

_ERASED_NOTES = "WITH RECURSIVE " + _AFFECTED_CTE + """, d(seq) AS (
    SELECT n.seq FROM note n JOIN unnest(%(rb)s::text[], %(ri)s::text[]) r(book, id) USING (book, id)
     WHERE n.erasure IS NULL
    UNION
    SELECT l.src FROM note_link l JOIN affected a ON a.book = l.dst_book AND a.content_id = l.dst_content_id
                                                 AND a.path = l.dst_path
     WHERE l.type = 'derived_from' AND l.creation
    UNION
    SELECT l.src FROM d JOIN note_link l ON l.dst_note = d.seq WHERE l.type = 'derived_from' AND l.creation)
SELECT n.seq, n.book, n.id FROM note n WHERE n.seq IN (SELECT seq FROM d) AND n.erasure IS NULL ORDER BY 2, 3
"""

# Notes that stay: they cite or link an affected passage or an erased note, but do not derive from it.
_REVIEW_NOTES = _WITH_AFFECTED + """
SELECT DISTINCT n.book, n.id FROM note n
 WHERE n.erasure IS NULL AND n.seq <> ALL(%(erased)s::bigint[]) AND (
       EXISTS (SELECT 1 FROM note_citation t JOIN affected a ON a.book = t.cite_book
                AND a.content_id = t.content_id AND a.path = t.path WHERE t.note_seq = n.seq AND t.kind = 'passage')
    OR EXISTS (SELECT 1 FROM note_link l WHERE l.src = n.seq AND NOT (l.type = 'derived_from' AND l.creation)
                AND (l.dst_note = ANY(%(erased)s::bigint[])
                     OR EXISTS (SELECT 1 FROM affected a WHERE a.book = l.dst_book AND a.content_id = l.dst_content_id
                                AND a.path = l.dst_path))))
 ORDER BY 1, 2
"""

_ANSWERS = _WITH_AFFECTED + """
SELECT a.id, a.source_books FROM answer a
 WHERE a.erasure IS NULL AND (a.id = ANY(%(ids)s::text[]) OR EXISTS (
       SELECT 1 FROM jsonb_array_elements(a.sources || a.citations) s JOIN affected f ON s->>'book' = f.book
        AND s->>'content_id' = f.content_id AND s->>'path' = f.path))
 ORDER BY 1
"""

_KEYED = _WITH_AFFECTED + " SELECT count(*) FROM {table} t JOIN affected a ON a.book = t.book " \
                          "AND a.content_id = t.content_id AND a.path = t.path WHERE {where}"


def _check_by(by: str) -> None:
    if not isinstance(by, str) or not authz.PRINCIPAL.match(by) or not by.startswith("user:"):
        raise ValueError("an erasure is ordered by a person: --by must be user:<name>")


def _require_curate(conn, by: str, books) -> None:
    """`by` holds curate on every one of `books`, or the plan is refused. The refusal never names a book."""
    if not all(authz.direct(conn, by, f"book:{b}", "curate").allowed for b in sorted(set(books))):
        raise PermissionError(REFUSED)


def _files_of(conn, book: str, content_id: str, path: str | None = None) -> list[str]:
    rows = conn.execute("SELECT e->>'sha256' FROM content_version cv CROSS JOIN LATERAL "
                        "jsonb_array_elements(cv.manifest) e WHERE cv.book = %s AND cv.id = %s "
                        "AND (%s::text IS NULL OR e->>'path' = %s)", (book, content_id, path, path)).fetchall()
    return [r[0] for r in rows]


def _held_digests(conn, digest_list) -> set[str]:
    """The digests that a published version or a received package lists. A digest that nothing lists is refused like
    one that lies in a book the caller may not touch, so the refusal does not tell the two apart."""
    rows = conn.execute(
        "SELECT e->>'sha256' FROM content_version cv CROSS JOIN LATERAL jsonb_array_elements(cv.manifest) e "
        "WHERE e->>'sha256' = ANY(%(d)s) UNION SELECT f->>'sha256' FROM package_import p "
        "CROSS JOIN LATERAL jsonb_array_elements(p.manifest -> 'files') f "
        "WHERE p.erasure IS NULL AND f->>'sha256' = ANY(%(d)s)", {"d": digest_list})
    return {r[0] for r in rows}


def _count(conn, sql: str, args: dict) -> int:
    return conn.execute(sql, args).fetchone()[0]


def plan(conn, **scope) -> dict:
    """The plan of an erasure: read only, no content, with its `plan_digest`; one snapshot of the database.
    Scope: by, digests, files, versions, notes, answers. ValueError: a bad scope. PermissionError: `by` lacks curate
    on a touched book (the book is not named)."""
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        return _plan(conn, **scope)[0]


def _plan(conn, *, by: str, digests=(), files=(), versions=(), notes=(), answers=()) -> tuple[dict, dict]:
    """(the plan, what `run` needs besides it: {keys, skill_files, scans})."""
    _check_by(by)
    if not (digests or files or versions or notes or answers):
        raise ValueError("name what to erase: --digest, --file, --version, --note or --answer")
    for d in digests:
        if not SHA256.match(d):
            raise ValueError(f"--digest must be 64 lowercase hex characters: {d!r}")
    named = [(FILE_SCOPE, f) for f in files] + [(VERSION_SCOPE, v) for v in versions] + [(VERSION_SCOPE, n) for n in notes]
    matches = []
    for pattern, text in named:
        if (m := pattern.match(text)) is None:
            raise ValueError(f"cannot read the scope {text!r}: use <book>/<path>@<content_id>, <book>@<content_id> "
                             "or <book>@nt_…")
        matches.append((m, text))
    # The books the caller names are checked before anything is looked up, so a missing item and a missing right
    # cannot be told apart.
    _require_curate(conn, by, [m["book"] for m, _ in matches])
    wanted = set(digests)
    for m, text in matches[:len(files)]:
        found = _files_of(conn, m["book"], m["content"], m["path"])
        if not found:
            raise ValueError(f"no such file: {text}")
        wanted.update(found)
    for m, text in matches[len(files):len(files) + len(versions)]:
        found = _files_of(conn, m["book"], m["content"])
        if not found:
            raise ValueError(f"no such version: {text}")
        wanted.update(found)
    requested = [(m["book"], m["content"]) for m, _ in matches[len(files) + len(versions):]]
    for book, ref in requested:
        if conn.execute("SELECT 1 FROM note WHERE book = %s AND id = %s AND erasure IS NULL", (book, ref)).fetchone() is None:
            raise ValueError(f"no such note: {book}@{ref}")
    digest_list = sorted(wanted)
    keys = [tuple(r) for r in conn.execute(_AFFECTED, (digest_list,))]
    arg = {"b": [k[0] for k in keys], "c": [k[1] for k in keys], "p": [k[2] for k in keys],
           "rb": [r[0] for r in requested], "ri": [r[1] for r in requested], "ids": list(answers)}

    erased_notes = conn.execute(_ERASED_NOTES, arg).fetchall()
    erased_seqs = [r[0] for r in erased_notes]
    review = conn.execute(_REVIEW_NOTES, {**arg, "erased": erased_seqs}).fetchall()
    answer_rows = conn.execute(_ANSWERS, arg).fetchall()
    missing = set(answers) - {r[0] for r in answer_rows}
    if missing:
        raise PermissionError(REFUSED)
    if set(digests) - _held_digests(conn, digest_list):
        raise PermissionError(REFUSED)
    imports = conn.execute("SELECT id, book FROM package_import p WHERE p.erasure IS NULL AND EXISTS ("
                           "SELECT 1 FROM jsonb_array_elements(p.manifest -> 'files') f WHERE f->>'sha256' = ANY(%s)) "
                           "ORDER BY id", (digest_list,)).fetchall()

    version_keys = sorted({(b, c) for b, c, _ in keys})
    by_version: dict[tuple, list[str]] = {}
    for b, c, path in keys:
        by_version.setdefault((b, c), []).append(path)
    scans = [r for r in conn.execute("SELECT book, content_id, skill_path, id FROM skill_scan "
                                     "WHERE erasure IS NULL AND (book, content_id) IN (SELECT * FROM unnest(%s::text[], "
                                     "%s::text[]))", ([v[0] for v in version_keys], [v[1] for v in version_keys]))
             if any(agentfiles.relative(r[2], p) is not None for p in by_version[(r[0], r[1])])]
    skill_files = [v for v, paths in by_version.items()
                   if any(p.rsplit("/", 1)[-1].lower() == agentfiles.SKILL_FILE for p in paths)]
    counts = {
        "blob": _count(conn, "SELECT count(*) FROM blob WHERE sha256 = ANY(%(d)s)", {"d": digest_list}),
        "chunk": _count(conn, _KEYED.format(table="chunk", where="t.erasure IS NULL"), arg),
        "chunk_vector": _count(conn, _KEYED.format(table="chunk_vector", where="true"), arg),
        "record_value": _count(conn, _KEYED.format(table="record_value", where="true"), arg),
        "skill_frontmatter": _count(conn, "SELECT count(*) FROM skill_frontmatter WHERE erasure IS NULL AND "
                                    "(book, content_id) IN (SELECT * FROM unnest(%(b)s::text[], %(c)s::text[]))",
                                    {"b": [v[0] for v in skill_files], "c": [v[1] for v in skill_files]}),
        "skill_scan": len(scans),
        "note": len(erased_notes), "answer": len(answer_rows), "package_import": len(imports),
    }
    if conn.execute("SELECT to_regclass('runbook_feedback')").fetchone()[0] is not None:
        counts["runbook_feedback"] = _count(conn, _KEYED.format(table="runbook_feedback",
                                                                where="t.erasure IS NULL AND t.note IS NOT NULL"), arg)

    if any(r[1] is None for r in imports):  # no book to hold curate on: refused, fail closed
        raise PermissionError(REFUSED)
    touched = ({k[0] for k in keys} | {r[1] for r in erased_notes} | {b for r in answer_rows for b in r[1]}
               | {r[1] for r in imports} | {m["book"] for m, _ in matches})
    _require_curate(conn, by, touched)
    held = {b for b in {r[0] for r in review} if authz.direct(conn, by, f"book:{b}", "curate").allowed}
    deliveries = conn.execute(
        "SELECT count(*), count(DISTINCT principal) FROM access_event e JOIN unnest(%(b)s::text[], %(c)s::text[], "
        "%(p)s::text[]) a(book, content_id, path) ON e.object = 'book:' || a.book AND e.content_id = a.content_id "
        "AND e.path = a.path WHERE e.allowed", arg).fetchone()
    exported = conn.execute("SELECT coalesce(sum(last_sequence), 0) FROM export_sequence WHERE book = ANY(%s)",
                            (sorted({k[0] for k in keys}),)).fetchone()[0]
    current = [{"book": b, "content_id": c} for b, c in conn.execute(
        "SELECT slug, current_content FROM book WHERE (slug, current_content) IN (SELECT * FROM unnest(%s::text[], "
        "%s::text[])) ORDER BY 1", ([v[0] for v in version_keys], [v[1] for v in version_keys]))]
    result = {
        "v": 1, "ordered_by": by, "digests": digest_list, "counts": counts,
        "files": [{"book": b, "content_id": c, "path": p} for b, c, p in keys],
        "notes": [r[2] for r in erased_notes], "answers": [r[0] for r in answer_rows], "imports": [r[0] for r in imports],
        "review": [{"kind": "note", "book": b, "ref": n} for b, n in review if b in held],
        "unresolved": [{"kind": "deliveries", "events": deliveries[0], "principals": deliveries[1]},
                       {"kind": "exports", "signed_packages_of_these_books": int(exported)},
                       # Fixed notes, no counts: a count would tell what exists outside the books of `by`.
                       {"kind": "review_not_listed", "note": "notes in books where --by lacks curate are not listed"},
                       {"kind": "imports_not_readable", "note": "a received package that failed verification has no "
                                                                "manifest; its files are not looked up"}],
        "warnings": [{"kind": "current_version", **c} for c in current],
    }
    work = {"keys": keys, "skill_files": skill_files, "scans": [r[3] for r in scans]}
    return {**result, "plan_digest": hashlib.sha256(ids.canonical(result)).hexdigest()}, work


# --- the readers (D89 S2): what an erasure took away, as a reader asks for it ----------------------------------

def of_digests(conn, digests) -> dict[str, str]:
    """{digest: er_…} of the digests that an erasure removed: their bytes are never accepted again."""
    return dict(conn.execute("SELECT i.ref, e.id FROM erasure_item i JOIN erasure e ON e.seq = i.erasure "
                             "WHERE i.kind = 'digest' AND i.ref = ANY(%s)", (sorted(set(digests)),)))


def of_notes(conn, note_ids) -> dict[str, str]:
    """{note id nt_…: er_…} of the notes that an erasure removed: their text is never accepted again."""
    return dict(conn.execute("SELECT i.ref, e.id FROM erasure_item i JOIN erasure e ON e.seq = i.erasure "
                             "WHERE i.kind = 'note' AND i.ref = ANY(%s)", (sorted(set(note_ids)),)))


def named(conn, correlation_ids) -> list[dict]:
    """[{erasure, kind, ref}] of the erased things that the requests `correlation_ids` touched: their answers, and
    the files that their access events read (AT-09). Ids only; no content."""
    ours = sorted(set(correlation_ids))
    answers = conn.execute(
        "SELECT e.id, 'answer', a.id FROM answer a JOIN erasure_item i ON i.kind = 'answer' AND i.ref = a.id "
        "JOIN erasure e ON e.seq = i.erasure WHERE a.correlation_id = ANY(%s)", (ours,))
    files = conn.execute(
        "SELECT DISTINCT e.id, 'digest', i.ref FROM access_event a "
        "JOIN content_version v ON v.book = substr(a.object, 6) AND v.id = a.content_id "
        "CROSS JOIN LATERAL jsonb_array_elements(v.manifest) m "
        "JOIN erasure_item i ON i.kind = 'digest' AND i.ref = m.value->>'sha256' "
        "JOIN erasure e ON e.seq = i.erasure "
        "WHERE a.correlation_id = ANY(%s) AND m.value->>'path' = a.path", (ours,))
    return [{"erasure": er, "kind": kind, "ref": ref} for er, kind, ref in sorted({*answers, *files})]


def erased_answers(conn, correlation_ids) -> set[str]:
    """The correlation ids among `correlation_ids` of the requests that made an answer which an erasure removed."""
    return {c for (c,) in conn.execute(
        "SELECT a.correlation_id FROM answer a JOIN erasure_item i ON i.kind = 'answer' AND i.ref = a.id "
        "WHERE a.correlation_id = ANY(%s)", (sorted(set(correlation_ids)),))}


# The erasure (er_…) of a passage row aliased `{c}`: its own mark, else the record of the digest of its file. The record
# decides, so a reader is right even when the row was not marked (yet).
PASSAGE_ERASURE = ("coalesce((SELECT e.id FROM erasure e WHERE e.seq = {c}.erasure), "
                   "(SELECT e.id FROM content_version v CROSS JOIN LATERAL jsonb_array_elements(v.manifest) m "
                   " JOIN erasure_item i ON i.kind = 'digest' AND i.ref = m.value->>'sha256' "
                   " JOIN erasure e ON e.seq = i.erasure WHERE v.book = {c}.book AND v.id = {c}.content_id "
                   " AND m.value->>'path' = {c}.path LIMIT 1))")


def lock(conn) -> None:
    """The one transaction-level lock of erasure and re-entry (migration 056 takes it in its commit checks). Hold it from
    the check to the write that the check guards: a decision that the record does not name something stays true until
    the transaction ends."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('kutuphane-erasure', 0))")


# --- the run (D89 S3) -----------------------------------------------------------------------------------------

REQUEST_REF = re.compile(r"^[A-Za-z0-9._:/#-]{1,80}\Z")  # a ticket number, as migration 055 holds it; never a name
NO_KEY = ("refused: an erasure is signed with the installation signing key; set KUTUPHANE_SIGNING_KEY "
          "(nothing was erased)")
# The tables a run changes (also the keys of its counts): each that changed gets a VACUUM once it has committed.
TOUCHED = ("blob", "chunk", "chunk_vector", "record_value", "answer", "package_import", "skill_frontmatter",
           "skill_scan", "runbook_feedback")
MANIFEST_MEMBERS = ("MANIFEST.json", "MANIFEST.sig")
# What reading an archive that someone else made can raise (a bad pax header is a ValueError, a short one an EOFError).
UNREADABLE = (tarfile.TarError, ValueError, EOFError, OverflowError)


def sources_erased(conn, sources) -> str | None:
    """The erasure (er_…) of the first of the passages `sources` ([{book, content_id, profile_id, path, ordinal}], as an
    answer stores them) that an erasure removed, else None. Takes the erasure lock and holds it to the end of the
    transaction: a run that commits later waits until this answer is stored, and one that committed earlier is seen."""
    lock(conn)
    cols = ("book", "content_id", "profile_id", "path", "ordinal")
    row = conn.execute(
        "SELECT x FROM (SELECT " + PASSAGE_ERASURE.format(c="chunk") + " AS x FROM chunk JOIN unnest(%s::text[], "
        "%s::text[], %s::text[], %s::text[], %s::int[]) s(book, content_id, profile_id, path, ordinal) "
        "USING (book, content_id, profile_id, path, ordinal)) t WHERE x IS NOT NULL LIMIT 1",
        [[s[c] for s in sources] for c in cols]).fetchone()
    return row[0] if row else None


def run(conn, key, *, by: str, plan_digest: str, basis: str, request_ref: str, **scope) -> dict:
    """Erase what the plan lists, in one transaction under the erasure lock, then VACUUM (FULL) the changed tables.
    `scope` is the scope of `plan`; the plan is computed again here and must give `plan_digest`. `key`: the Ed25519
    installation key that signs the record. A plan that was run before changes nothing and returns its record.
    {changed, erasure (er_… or None), counts, vacuum, earlier (the records that already erased everything, when there
    was nothing new)}. ValueError: a refusal (nothing was erased); PermissionError:
    `by` lacks curate on a touched book."""
    _check_by(by)
    if key is None:
        raise ValueError(NO_KEY)
    if not (isinstance(plan_digest, str) and SHA256.match(plan_digest)):
        raise ValueError("--plan must be the plan_digest that `erase plan` printed")
    if basis not in BASES:
        raise ValueError(f"--basis must be one of: {', '.join(BASES)}")
    if not (isinstance(request_ref, str) and REQUEST_REF.match(request_ref)):
        raise ValueError("--request-ref must be a ticket or file number: letters, digits and . _ : / # - only, at most "
                         "80 characters; never a name or free text")
    with conn.transaction():
        lock(conn)  # the first statement: every later statement sees what committed before the lock was ours
        fingerprint = _scope_fingerprint(scope)
        done = conn.execute("SELECT seq, id, summary FROM erasure WHERE summary->>'plan' = %s", (plan_digest,)).fetchone()
        if done:  # the same right as for the first run: a record is not handed to a person who lacks curate now
            _require_curate(conn, by, _record_books(conn, done[0]))
            if done[2].get("scope") != fingerprint:
                raise ValueError("refused: this plan digest was run for another scope (nothing was changed)")
            result = {"changed": False, "erasure": done[1],
                      "counts": {k: v for k, v in done[2].items() if k not in ("plan", "scope")}}
        else:
            result = _apply(conn, key, plan_digest, fingerprint, basis, request_ref, {"by": by, **scope})
    return {**result, "vacuum": _vacuum(conn, result["counts"], result["erasure"])}


def _scope_fingerprint(scope: dict) -> str:
    """A hash of what the person named (digests, files, versions, notes, answers; not who): the record keeps it, so
    the same plan digest cannot be run again for another scope. Names are hashed, not stored."""
    named = {k: sorted(scope.get(k) or ()) for k in ("digests", "files", "versions", "notes", "answers")}
    return hashlib.sha256(ids.canonical(named)).hexdigest()


def _record_books(conn, seq: int) -> list[str]:
    """The books that the record `seq` touched: the versions that list its digests, the source books of its answers
    and the books of its packages (a package that failed verification names none)."""
    return [b for (b,) in conn.execute(
        "SELECT DISTINCT b FROM (SELECT cv.book AS b FROM erasure_item i CROSS JOIN content_version cv "
        "CROSS JOIN LATERAL jsonb_array_elements(cv.manifest) e WHERE i.erasure = %(s)s AND i.kind = 'digest' "
        "AND e->>'sha256' = i.ref UNION SELECT unnest(a.source_books) FROM erasure_item i JOIN answer a "
        "ON a.id = i.ref WHERE i.erasure = %(s)s AND i.kind = 'answer' UNION SELECT p.book FROM erasure_item i "
        "JOIN package_import p ON p.id::text = i.ref WHERE i.erasure = %(s)s AND i.kind = 'import' "
        "UNION SELECT p.book FROM erasure_item i JOIN package_import p ON p.manifest @> jsonb_build_object("
        "'files', jsonb_build_array(jsonb_build_object('sha256', i.ref))) WHERE i.erasure = %(s)s "
        "AND i.kind = 'digest') t WHERE b IS NOT NULL", {"s": seq})]


def _apply(conn, key, plan_digest: str, fingerprint: str, basis: str, request_ref: str, scope: dict) -> dict:
    plan, work = _plan(conn, **scope)
    if plan["plan_digest"] != plan_digest:
        raise ValueError("refused: the plan changed since it was read; run `erase plan` again, check it, and use its "
                         "new digest (nothing was erased)")
    if plan["notes"]:
        raise ValueError("refused: this plan erases notes, and `erase run` does not erase notes in this version "
                         "(nothing was erased)")
    open_jobs = conn.execute("SELECT count(*) FROM ask_job WHERE status = 'queued' OR "
                             "(status = 'running' AND lease_until > now())").fetchone()[0]
    if open_jobs:  # one of them may have read a passage of this plan; run again when they end
        raise ValueError(f"refused: {open_jobs} ask job(s) are open; run again when they have ended (nothing was erased)")

    digests = plan["digests"]
    gone = of_digests(conn, digests)
    new = sorted(set(digests) - set(gone))
    unread = _unread_imports(conn, new) if new else []
    answer_rows = conn.execute("SELECT id, body FROM answer WHERE id = ANY(%s) AND erasure IS NULL ORDER BY id",
                               (plan["answers"],)).fetchall()
    # the hash is made in the database and a package is read one at a time: memory does not grow with their size
    import_rows = conn.execute("SELECT id, encode(sha256(package), 'hex') FROM package_import WHERE id = ANY(%s) "
                               "AND erasure IS NULL ORDER BY id", (sorted({*plan["imports"], *unread}),)).fetchall()
    if not (new or answer_rows or import_rows):
        return {"changed": False, "erasure": None, "counts": {}, "earlier": sorted(set(gone.values()))}
    items = ([{"kind": "digest", "ref": d, "sha256": None} for d in new]
             + [{"kind": "answer", "ref": i, "sha256": ids.sha256_hex(b.encode()) if b is not None else None}
                for i, b in answer_rows]
             + [{"kind": "import", "ref": str(i), "sha256": h} for i, h in import_rows])
    counts = {**{k: v for k, v in plan["counts"].items() if k != "note"}, "digest": len(new),
              "package_import": len(import_rows)}
    record = body(datetime.now(timezone.utc), plan["ordered_by"], basis, request_ref, items,
                  {"plan": plan_digest, "scope": fingerprint, **counts})
    last = conn.execute("SELECT hash FROM erasure ORDER BY seq DESC LIMIT 1").fetchone()
    sealed = seal(bytes(last[0]) if last else GENESIS, record, key)
    seq = conn.execute(
        "INSERT INTO erasure (id, at, ordered_by, basis, request_ref, summary, prev, hash, signer, signature) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING seq",
        (sealed["id"], datetime.fromisoformat(record["at"]), record["ordered_by"], basis, request_ref,
         Jsonb(record["summary"]), sealed["prev"], sealed["hash"], sealed["signer"], sealed["signature"])).fetchone()[0]
    conn.cursor().executemany("INSERT INTO erasure_item (erasure, kind, ref, sha256) VALUES (%s, %s, %s, %s)",
                              [(seq, i["kind"], i["ref"], bytes.fromhex(i["sha256"]) if i["sha256"] else None)
                               for i in record["items"]])

    keys = work["keys"]
    arg = {"b": [k[0] for k in keys], "c": [k[1] for k in keys], "p": [k[2] for k in keys], "seq": seq,
           "d": digests, "answers": [i for i, _ in answer_rows]}
    keyed = "unnest(%(b)s::text[], %(c)s::text[], %(p)s::text[]) AS a(book, content_id, path)"
    on = "a.book = t.book AND a.content_id = t.content_id AND a.path = t.path"
    done = {
        "chunk_vector": conn.execute(f"DELETE FROM chunk_vector t USING {keyed} WHERE {on}", arg).rowcount,
        "record_value": conn.execute(f"DELETE FROM record_value t USING {keyed} WHERE {on}", arg).rowcount,
        "chunk": conn.execute(f"UPDATE chunk t SET text = '', tsv = ''::tsvector, erasure = %(seq)s FROM {keyed} "
                              f"WHERE {on} AND t.erasure IS NULL", arg).rowcount,
        "blob": conn.execute("DELETE FROM blob WHERE sha256 = ANY(%(d)s)", arg).rowcount,
        "answer": conn.execute("UPDATE answer SET body = NULL, erasure = %(seq)s WHERE id = ANY(%(answers)s) "
                               "AND erasure IS NULL", arg).rowcount,
        "skill_frontmatter": conn.execute(
            "UPDATE skill_frontmatter SET skills = '{}'::jsonb, erasure = %s WHERE erasure IS NULL AND (book, "
            "content_id) IN (SELECT * FROM unnest(%s::text[], %s::text[]))",
            (seq, [v[0] for v in work["skill_files"]], [v[1] for v in work["skill_files"]])).rowcount,
        "skill_scan": conn.execute("UPDATE skill_scan SET findings = '[]'::jsonb, erasure = %s WHERE erasure IS NULL "
                                   "AND id = ANY(%s)", (seq, work["scans"])).rowcount,
    }
    if "runbook_feedback" in counts:
        done["runbook_feedback"] = conn.execute(
            f"UPDATE runbook_feedback t SET note = NULL, erasure = %(seq)s FROM {keyed} WHERE {on} "
            "AND t.erasure IS NULL AND t.note IS NOT NULL", arg).rowcount
    done["package_import"] = 0
    for pid, _ in import_rows:
        package = bytes(conn.execute("SELECT package FROM package_import WHERE id = %s", (pid,)).fetchone()[0])
        _clear_import(conn, seq, sealed["id"], pid, package, pid in unread)
        done["package_import"] += 1
    if done != {k: counts[k] for k in done}:  # the plan was computed under this lock: it cannot differ
        raise RuntimeError("the erasure and its plan disagree; nothing was erased")
    return {"changed": True, "erasure": sealed["id"], "counts": counts}


def _unread_imports(conn, digests: list[str]) -> list[int]:
    """The received packages that failed verification (no manifest, so the plan cannot find their files) and keep
    an erased file, or cannot be read as a tar: once a digest is erased, such a package cannot be shown clean."""
    candidates = [pid for (pid,) in conn.execute("SELECT id FROM package_import WHERE manifest IS NULL AND erasure IS NULL "
                                                 "AND octet_length(package) > 0 ORDER BY id").fetchall()]
    found = set()
    for pid in candidates:  # one package in memory at a time
        if _holds(bytes(conn.execute("SELECT package FROM package_import WHERE id = %s", (pid,)).fetchone()[0]),
                  set(digests)):
            found.add(pid)
    rest = [pid for pid in candidates if pid not in found]
    if rest:  # the bytes of an erased file anywhere in the package: the database compares, no file is read here
        found |= {pid for (pid,) in conn.execute(
            "SELECT DISTINCT p.id FROM package_import p JOIN blob b ON b.sha256 = ANY(%s) WHERE p.id = ANY(%s) "
            "AND octet_length(b.data) > 0 AND position(b.data in p.package) > 0", (digests, rest))}
    return sorted(found)


def _holds(package: bytes, digests: set[str]) -> bool:
    """The package may keep an erased file: a regular member (any name) is one, data lies after the end of the archive,
    a member is sparse or claims more bytes than the package has (it is not opened: its size is not trusted), or it
    cannot be read as a tar. A member that is itself an archive or a compressed stream (its first bytes say so) is not
    opened: the package is cleared whole. A file that someone hid by other means (encoded, encrypted) cannot be found."""
    try:
        with tarfile.open(fileobj=io.BytesIO(package), mode="r:") as tar:
            for member in tar:
                if not member.isreg() and member.size:  # a type that the reader skips with its data: not inspected
                    return True
                if member.isreg():
                    if member.issparse() or member.size > len(package):
                        return True
                    digest, source = hashlib.sha256(), tar.extractfile(member)
                    first, carry = True, b""
                    while chunk := source.read(1 << 20):
                        if first and _is_container(chunk):
                            return True
                        # a zip may start with any prefix (a self-extracting file); its end record says what it is
                        if _ZIP_END in carry + chunk:
                            return True
                        first, carry = False, chunk[-(len(_ZIP_END) - 1):]
                        digest.update(chunk)
                    if digest.hexdigest() in digests:
                        return True
            return bool(package[tar.offset:].strip(b"\0"))
    except UNREADABLE:
        return True


# The first bytes of an archive or a compressed stream: gzip, bzip2, xz, zstd, zip, zlib; a tar has `ustar` at 257.
_CONTAINER_MAGIC = (b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00", b"\x28\xb5\x2f\xfd", b"PK\x03\x04", b"PK\x05\x06")


_ZIP_END = b"PK\x05\x06"  # the end-of-central-directory record, which every zip has, whatever precedes it


def _is_zlib(head: bytes) -> bool:
    """An RFC 1950 header, for any window size: method 8, a window of 2^(8+CINFO) with CINFO up to 7, and the two header
    bytes a multiple of 31. It also matches some plain text by chance: the package is then cleared, which is the safe side."""
    return len(head) >= 2 and head[0] & 0x0F == 8 and head[0] >> 4 <= 7 and (head[0] * 256 + head[1]) % 31 == 0


def _is_tar_header(head: bytes) -> bool:
    """A tar header of any format (V7, ustar, GNU, pax): 512 bytes whose checksum field (the octal sum of the bytes with
    that field read as spaces) is right. A block of zeros is not one."""
    if len(head) < 512 or not any(head[:512]):
        return False
    field = head[148:156].strip(b"\0 ")
    if not field or any(c not in b"01234567" for c in field):
        return False
    return int(field, 8) in (sum(head[:148]) + 8 * 32 + sum(head[156:512]),
                             sum(b if b < 128 else b - 256 for b in head[:148]) + 8 * 32
                             + sum(b if b < 128 else b - 256 for b in head[156:512]))


def _is_container(head: bytes) -> bool:
    return head.startswith(_CONTAINER_MAGIC) or _is_tar_header(head) or _is_zlib(head)


def _manifest_only(package: bytes) -> bytes:
    """The tar of a package without its content members: MANIFEST.json and MANIFEST.sig, as they were. b"" when the
    package cannot be read."""
    try:
        with tarfile.open(fileobj=io.BytesIO(package), mode="r:") as tar:
            kept = {m.name: tar.extractfile(m).read() for m in tar if m.isreg() and m.name in MANIFEST_MEMBERS}
    except UNREADABLE:
        return b""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in MANIFEST_MEMBERS:
            if name in kept:
                info = tarfile.TarInfo(name)
                info.size, info.mtime = len(kept[name]), 0
                tar.addfile(info, io.BytesIO(kept[name]))
    return out.getvalue()


def _clear_import(conn, seq: int, er: str, pid: int, package: bytes, unread: bool) -> None:
    """The package keeps no content member; a package that was awaiting approval is rejected, so it cannot publish a
    file that is gone. A package that failed verification has no manifest to keep: nothing of it stays."""
    sql = ("UPDATE package_import SET package = %s, findings = '[]'::jsonb, diff = NULL, erasure = %s, "
           "reasons = reasons || %s, decided_by = CASE WHEN status = 'verified' THEN ordered.who ELSE decided_by END, "
           "decided_at = CASE WHEN status = 'verified' THEN now() ELSE decided_at END, "
           "status = CASE WHEN status = 'verified' THEN 'rejected' ELSE status END "
           "FROM (SELECT ordered_by AS who FROM erasure WHERE seq = %s) ordered WHERE id = %s")
    for clean in ((b"",) if unread else (_manifest_only(package), b"")):
        try:
            with conn.transaction():
                conn.execute(sql, (clean, seq, Jsonb([f"erased ({er})"]), seq, pid))
            return
        except psycopg.errors.RaiseException:  # a package of another form: the next, emptier form
            continue
    raise RuntimeError("a package could not be cleared; nothing was erased")


# Who can still see the rows that the erasure deleted or replaced: a session, a replication slot or a prepared
# transaction whose snapshot is not newer than the erasure transaction. While one exists, VACUUM keeps the old row
# versions (their bytes) in the file, whatever it reports.
_HOLDERS = """
SELECT count(*) FROM (
    SELECT coalesce(backend_xmin, backend_xid) AS x FROM pg_stat_activity
     WHERE pid <> pg_backend_pid() AND backend_type <> 'autovacuum worker'
    UNION ALL SELECT xmin FROM pg_replication_slots
    UNION ALL SELECT catalog_xmin FROM pg_replication_slots
    UNION ALL SELECT transaction FROM pg_prepared_xacts) h
 WHERE x IS NOT NULL AND age(x) >= age(%s::xid)
"""


def _vacuum(conn, counts: dict, record_id: str | None) -> str:
    """VACUUM (FULL) of the tables that the run changed, outside any transaction: a plain VACUUM frees the dead rows
    for reuse but leaves their bytes in the file (tried on PostgreSQL 17); FULL writes the table and its indexes anew.
    It locks the table while it runs. Then the planner statistics are rebuilt: they hold values of the erased text
    (`pg_stats.most_common_vals`, `most_common_elems`) and `VACUUM FULL` does not touch them. Each changed table is
    ANALYZEd, and `pg_statistic` (and `pg_statistic_ext_data` when a table has extended statistics) gets a
    `VACUUM (FULL)`, which only a superuser may run on a catalog. 'ok' only when no older snapshot held the old row
    versions before or after it and the statistics step ran; else 'blocked …' (the bytes stay until those end: run the
    command again), 'unverified …' or why it did not run."""
    if record_id is None:  # this command erased nothing, so it has no snapshot to compare with and no table to vacuum
        return ("not run: this command erased nothing, so it did not vacuum or check anything; run the command of the "
                "earlier erasure again to vacuum and check its tables")
    tables = [t for t in TOUCHED if counts.get(t)]
    if not tables:
        return "ok"
    try:
        sees_all = _sees_sessions(conn)
        xid = conn.execute("SELECT xmin::text FROM erasure WHERE id = %s", (record_id,)).fetchone()[0]
        holders = conn.execute(_HOLDERS, (xid,)).fetchone()[0] if int(xid) > 2 else 0  # 2: frozen, long ago
        for table in tables:
            if conn.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is not None:
                conn.execute(f"VACUUM (FULL) {table}")
        # the old rows of the statistics die in the transaction of `_statistics`: a snapshot that is not newer than
        # it can still see them, even if it was opened after the erasure committed; it is looked for right after that
        # transaction (a session may end during the rewrite that follows) and again at the end
        stats_done, stats_xid, in_between = _statistics(conn, tables)
        holders = max(holders, in_between, conn.execute(_HOLDERS, (stats_xid or xid,)).fetchone()[0])
    except psycopg.Error as exc:
        return f"failed ({type(exc).__name__}): run VACUUM (FULL) by hand on {', '.join(tables)}"
    if holders:
        return (f"blocked: {holders} other session(s), slot(s) or prepared transaction(s) hold a snapshot from before "
                "the erasure, so the old bytes stay in the files until they end; run the same command again then")
    if not stats_done:
        return ("unverified: the planner statistics of the changed tables may still hold values of the erased text: "
                "this database role is not a superuser, so it cannot run VACUUM (FULL) on pg_statistic; run the same "
                "command with the owner role, or run ANALYZE on " + ", ".join(tables) + " and VACUUM (FULL) "
                "pg_statistic (and pg_statistic_ext_data) as a superuser")
    if not sees_all:
        return ("unverified: this database role cannot see the snapshots of other sessions (it is not a superuser and "
                "not a member of pg_read_all_stats), so it cannot tell whether old bytes stay in the files; grant "
                "pg_read_all_stats to it and run the same command again")
    return "ok"


def _statistics(conn, tables: list[str]) -> tuple[bool, str | None, int]:
    """Rebuild the planner statistics of the changed tables (and of their indexes), which hold values of the erased text.
    As a superuser: in one transaction the old statistics are cleared, so that a table that is now empty (ANALYZE keeps
    the old statistics of an empty table) and a column that ANALYZE does not visit keep nothing, and the tables are
    ANALYZEd; then `pg_statistic` (and `pg_statistic_ext_data` when extended statistics exist) is rewritten by
    `VACUUM (FULL)`. Returns (done, the transaction id of the clearing transaction, the snapshot holders that were found
    right after it). (False, None, 0) when the role may not change a catalog: ANALYZE alone leaves the old row versions in `pg_statistic`, so it is run for the planner only."""
    present = [t for t in tables if conn.execute("SELECT to_regclass(%s)", (t,)).fetchone()[0] is not None]
    if not conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]:
        for table in present:
            conn.execute(f"ANALYZE {table}")
        return False, None, 0
    with conn.transaction():
        conn.execute("DELETE FROM pg_statistic WHERE starelid = ANY(%(r)s::regclass[]) OR starelid IN (SELECT indexrelid "
                     "FROM pg_index WHERE indrelid = ANY(%(r)s::regclass[]))", {"r": present})
        extended = conn.execute("SELECT EXISTS (SELECT 1 FROM pg_statistic_ext e WHERE e.stxrelid = ANY(%s::regclass[]))",
                                (present,)).fetchone()[0]
        if extended:
            conn.execute("UPDATE pg_statistic_ext_data SET stxdndistinct = NULL, stxddependencies = NULL, stxdmcv = NULL, "
                         "stxdexpr = NULL WHERE stxoid IN (SELECT oid FROM pg_statistic_ext WHERE stxrelid = "
                         "ANY(%s::regclass[]))", (present,))
        for table in present:
            conn.execute(f"ANALYZE {table}")
        xid = conn.execute("SELECT pg_current_xact_id()::xid::text").fetchone()[0]
    holders = conn.execute(_HOLDERS, (xid,)).fetchone()[0]
    _rewrite_catalogs(conn, extended)
    return True, xid, holders


def _rewrite_catalogs(conn, extended: bool) -> None:
    conn.execute("VACUUM (FULL) pg_statistic")
    if extended:
        conn.execute("VACUUM (FULL) pg_statistic_ext_data")


def _sees_sessions(conn) -> bool:
    """The role sees `backend_xmin` and `backend_xid` of the sessions of other roles (pg_stat_activity hides them
    from a role that is neither a superuser nor a member of pg_read_all_stats, and the count would be zero)."""
    return conn.execute("SELECT rolsuper OR pg_has_role(current_user, 'pg_read_all_stats', 'MEMBER') FROM pg_roles "
                        "WHERE rolname = current_user").fetchone()[0]


# --- the external copy -----------------------------------------------------------------------------------------

def record_line(conn, record_id: str) -> dict:
    """A record as one line of the external copy: its body (ids, hashes, counts; no content, no name) and its seal."""
    seq, at, by, basis, ref, summary, prev, digest, signer, signature = conn.execute(
        "SELECT seq, at, ordered_by, basis, request_ref, summary, prev, hash, signer, signature FROM erasure "
        "WHERE id = %s", (record_id,)).fetchone()
    items = [{"kind": k, "ref": r, "sha256": s.hex() if s else None} for k, r, s in conn.execute(
        "SELECT kind, ref, sha256 FROM erasure_item WHERE erasure = %s", (seq,))]
    return {**body(at, by, basis, ref, items, summary), "id": record_id, "prev": bytes(prev).hex(),
            "hash": bytes(digest).hex(), "signer": signer, "signature": bytes(signature).hex()}


def _parse_copy(raw: bytes, label) -> tuple[list[dict], tuple[int, bytes] | None, bool]:
    """(records, torn, newline) of the bytes of an external copy. `torn`: (the length to cut the file to, the cut-off
    bytes) when the last line is not a whole record (a write that did not finish), else None. `newline`: the last
    record is whole but lacks its newline."""
    torn, newline = None, False
    if raw and not raw.endswith(b"\n"):
        head, _, last = raw.rpartition(b"\n")
        try:
            json.loads(last)
            newline = True
        except ValueError:
            torn = (len(head) + 1 if head else 0, last)
            raw = raw[:torn[0]]
    try:
        records = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
        if all(isinstance(r, dict) for r in records):
            return records, torn, newline
    except ValueError:
        pass
    raise ValueError(f"{label} is not a file of erasure records (one JSON record per line)")


def _open_copy(path: Path) -> int:
    """The descriptor of the file, opened once and never through a symbolic link, and checked on that descriptor: a
    regular file of this user that no one else can read. A new file is created `0600`, and only if it is new."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW)
    except FileNotFoundError:
        fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        os.close(fd)
        raise ValueError(f"{path} must be a regular file of this user that no one else can read (chmod 600)")
    return fd


def _line(conn, record_id: str) -> bytes:
    return json.dumps(record_line(conn, record_id), sort_keys=True, separators=(",", ":")).encode() + b"\n"


def sync_external(conn, path) -> int:
    """Bring the external JSONL (created 0600) up to the chain: write, in chain order, every record that the file does
    not hold yet. Under the erasure lock, which is taken before the file is opened, so two runs cannot write their
    records in the wrong order or twice, and a record that an earlier attempt missed is written now. The file is opened
    once, without following a link, and everything is read, checked and written through that one descriptor. It must
    already be the start of the chain, once each, in order and equal to the records of the database; else it is
    refused and not changed. A last line that an earlier write did not finish is cut off first, if it is the start of
    the next record. The file and its folder are flushed to disk on every call, so a success is reported only after
    that. Returns the number of records written."""
    path = Path(path)
    with conn.transaction():
        lock(conn)
        fd = _open_copy(path)
        try:
            chain = [rid for (rid,) in conn.execute("SELECT id FROM erasure ORDER BY seq")]
            os.lseek(fd, 0, os.SEEK_SET)
            with os.fdopen(os.dup(fd), "rb") as source:
                records, torn, newline = _parse_copy(source.read(), path)
            listed = [r.get("id") for r in records]
            todo = chain[len(listed):]
            if (listed != chain[:len(listed)] or any(not _same(r, record_line(conn, r["id"])) for r in records)
                    # a cut-off last line is the start of the next record of the chain, and nothing else
                    or (torn is not None and not (todo and _line(conn, todo[0]).startswith(torn[1])))):
                raise ValueError(f"{path} is not the start of the chain of erasure records, once each, in order and as "
                                 "the database holds them; it was not changed")
            if torn is not None:
                os.ftruncate(fd, torn[0])
            data = (b"\n" if newline else b"") + b"".join(_line(conn, rid) for rid in todo)
            view = memoryview(data)
            while view:  # a write can be short; the file is complete only when every byte is in it
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    return len(todo)


def external_records(path) -> list[dict]:
    """The records of an external copy, in file order."""
    records, torn, _ = _parse_copy(Path(path).read_bytes(), path)
    if torn is not None:
        raise ValueError(f"{path} ends with a line that is not a whole record; run `erase run --append-to` again")
    if not records or not all(isinstance(r, dict) and isinstance(r.get("id"), str) for r in records):
        raise ValueError(f"{path} holds no erasure record, or a line without an id")
    return records
