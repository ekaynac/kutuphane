"""Legal erasure (D89, #271): the plan of an erasure and the check of its record. Slice S1: nothing here writes.

A person orders an erasure (`--by user:…`) and must hold `curate` on every book it touches. The plan lists what an
erasure would remove (counts, digests, ids, `(book, version, path)`), never content. Its digest is the hash of the
canonical plan; a later `erase run` (S3) must find the same digest.

The record of an erasure is chained: hash = sha256(prev || canonical body), signed with the installation key
(`signing.py`, the key of the packages). `verify` walks it.
"""
import hashlib
import re
from datetime import timezone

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


def verify(conn, public=None) -> dict:
    """Walk the chain by `seq`: link, hash, id and (with `public`, an Ed25519 public key) the signature of each
    record. {ok, records, signatures, first_bad_seq, problem}. Without a key the signatures are not checked.
    One snapshot: a record that is written while this runs is not half seen."""
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        return _walk(conn, public)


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
        return _plan(conn, **scope)


def _plan(conn, *, by: str, digests=(), files=(), versions=(), notes=(), answers=()) -> dict:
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
    return {**result, "plan_digest": hashlib.sha256(ids.canonical(result)).hexdigest()}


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
