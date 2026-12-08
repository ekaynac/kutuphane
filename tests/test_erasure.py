"""D89 (#271, S1): the erasure record, its guards, `erase plan` (read only) and `erase verify`."""
import io
import json
import os
import tarfile
from datetime import datetime, timedelta, timezone
from importlib.resources import files

import psycopg
import pytest
from psycopg.types.json import Jsonb

from conftest import TEST_DSN_ENV
from kutuphane import authz, catalog, cli, erasure, profiles, signing
from kutuphane import db as dbmod
from kutuphane.policy import make_policy
from kutuphane.source import read_source
from test_curation_db import APP, db, refused, run  # noqa: F401 (db is a fixture)
from test_notes import J, allow, env, handle, journal, mcp, propose, row  # noqa: F401 (env is a fixture)

CURATOR = "user:kurator"
POLICY = make_policy(sensitivity="normal", egress="local_only", protection="standard")
T0 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


def tar_of(members: dict[str, bytes], *, trailing: bytes = b"", uname: str = "") -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.uname = len(data), 0, uname
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue() + trailing


MANIFEST = {"book": "alfa"}
SIG = b"A" * 86 + b"=="
CLEAN = tar_of({"MANIFEST.json": b'{"book": "alfa"}', "MANIFEST.sig": SIG})
FULL = tar_of({"MANIFEST.json": b'{"book": "alfa"}', "MANIFEST.sig": SIG, "content/index.md": b"personal data"})


def new_key(path):
    signing.generate(path)
    return signing.load_private(path)


@pytest.fixture
def key(tmp_path):
    return new_key(tmp_path / "k.pem")


def add_record(conn, prev, key, n, items=None, seq=None):
    """A hand-made record n: its items, hash and signature, as `erase run` (S3) will write them."""
    items = items if items is not None else [{"kind": "digest", "ref": f"{n:064x}", "sha256": None}]
    record = erasure.body(T0 + timedelta(minutes=n), CURATOR, "kvkk_m7", f"TICKET-{n}", items, {"digests": len(items)})
    sealed = erasure.seal(prev, record, key)
    seq = conn.execute(
        "INSERT INTO erasure (seq, id, at, ordered_by, basis, request_ref, summary, prev, hash, signer, signature) "
        "VALUES (coalesce(%s, nextval('memory_seq')), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING seq",
        (seq, sealed["id"], T0 + timedelta(minutes=n), CURATOR, "kvkk_m7", f"TICKET-{n}", Jsonb({"digests": len(items)}),
         prev, sealed["hash"], sealed["signer"], sealed["signature"])).fetchone()[0]
    for item in items:
        conn.execute("INSERT INTO erasure_item (erasure, kind, ref, sha256) VALUES (%s, %s, %s, %s)",
                     (seq, item["kind"], item["ref"], bytes.fromhex(item["sha256"]) if item["sha256"] else None))
    return seq, sealed["hash"]


def chain(conn, key, n=3):
    prev, seqs = erasure.GENESIS, []
    for i in range(1, n + 1):
        seq, prev = add_record(conn, prev, key, i)
        seqs.append(seq)
    return seqs


def owner(conn, sql, *params):
    """What only the owner may do: the triggers are a safety net, not the trust boundary."""
    conn.execute("ALTER TABLE erasure DISABLE TRIGGER USER")
    conn.execute("ALTER TABLE erasure_item DISABLE TRIGGER USER")
    try:
        conn.execute(sql, params)
    finally:
        conn.execute("ALTER TABLE erasure ENABLE TRIGGER USER")
        conn.execute("ALTER TABLE erasure_item ENABLE TRIGGER USER")


# --- migration ------------------------------------------------------------------------------------------------

def _scripts():
    return sorted((f for f in files("kutuphane.migrations").iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)


def test_055_applies_on_a_database_at_054_with_data(conn, okf_dir, monkeypatch):
    monkeypatch.setattr(erasure, "of_digests", lambda *a: {})  # publishes into a schema before 055: no erasure table yet
    conn.execute("DROP SCHEMA public CASCADE")
    conn.execute("CREATE SCHEMA public")
    conn.execute("CREATE TABLE schema_migration (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
    for script in _scripts():
        if script.name >= "055":
            break
        conn.execute(script.read_text())
        conn.execute("INSERT INTO schema_migration (name) VALUES (%s)", (script.name,))
    catalog.publish(conn, book="kitap", title="kitap", files=read_source(okf_dir), policy=POLICY,
                    profile=profiles.spec("chunked"))
    conn.execute("INSERT INTO answer (id, correlation_id, principal, question, status, body) "
                 "VALUES ('a1', 'c', 'user:x', 'q', 'answered', 'text')")
    chunks = conn.execute("SELECT count(*) FROM chunk").fetchone()[0]
    assert chunks > 0 and dbmod.migrate(conn) == ["055_erasure.sql", "056_erasure_marks_complete.sql"]
    assert conn.execute("SELECT count(*) FROM chunk WHERE erasure IS NULL").fetchone()[0] == chunks
    assert conn.execute("SELECT erasure, body FROM answer").fetchone() == (None, "text")
    catalog.publish(conn, book="kitap2", title="kitap2", files=read_source(okf_dir), policy=POLICY,  # old paths run
                    profile=profiles.spec("chunked"))


def test_the_app_role_reads_the_record_and_writes_neither_it_nor_a_stored_answer(db, key):
    chain(db, key, 1)
    db.execute("INSERT INTO answer (id, correlation_id, principal, question, status, body) "
               "VALUES ('a1', 'c', 'user:x', 'q', 'answered', 'text')")
    assert run(db, "SELECT count(*) FROM erasure", role=APP) == (1,)
    run(db, "INSERT INTO answer (id, correlation_id, principal, question, status) "
            "VALUES ('a2', 'c', 'user:x', 'q', 'not_in_library')", role=APP)  # asking still works
    for sql in ("UPDATE answer SET body = NULL", "DELETE FROM answer", "UPDATE erasure SET basis = 'other'",
                "DELETE FROM erasure", "UPDATE erasure_item SET ref = 'x'",
                "INSERT INTO erasure_item (erasure, kind, ref) VALUES (1, 'digest', 'x')"):
        refused(db, sql, role=APP, error=psycopg.errors.InsufficientPrivilege)


# --- guards ---------------------------------------------------------------------------------------------------

def test_the_record_is_append_only(conn, key):
    seq = chain(conn, key, 1)[0]
    for sql in ("UPDATE erasure SET basis = 'other' WHERE seq = %s", "DELETE FROM erasure WHERE seq = %s",
                "UPDATE erasure_item SET ref = 'x' WHERE erasure = %s", "DELETE FROM erasure_item WHERE erasure = %s"):
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute(sql, (seq,))
    for table in ("erasure", "erasure_item"):
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute(f"TRUNCATE {table} CASCADE")
    assert erasure.verify(conn)["records"] == 1


def test_a_request_ref_is_a_ticket_not_a_name(conn, key):
    sealed = erasure.seal(erasure.GENESIS, erasure.body(T0, CURATOR, "kvkk_m7", "x", [], {}), key)
    for bad in ("Ayşe Yılmaz", "free text with spaces", "x" * 81, ""):
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO erasure (id, at, ordered_by, basis, request_ref, summary, prev, hash, signer, "
                         "signature) VALUES (%s, %s, %s, 'kvkk_m7', %s, '{}', %s, %s, 's', %s)",
                         (sealed["id"], T0, CURATOR, bad, erasure.GENESIS, sealed["hash"], sealed["signature"]))


def _record(conn, key):
    return chain(conn, key, 1)[0]


def test_a_chunk_is_marked_only_while_its_text_is_cleared(env, key):
    seq = _record(env, key)
    pk = env.execute("SELECT book, content_id, path, ordinal FROM chunk ORDER BY path, ordinal LIMIT 1").fetchone()
    where = "WHERE book = %s AND content_id = %s AND path = %s AND ordinal = %s"
    with pytest.raises(psycopg.errors.RaiseException, match="cleared"):  # content stays
        env.execute(f"UPDATE chunk SET erasure = %s {where}", (seq, *pk))
    env.execute(f"UPDATE chunk SET erasure = %s, text = '', tsv = ''::tsvector {where}", (seq, *pk))
    with pytest.raises(psycopg.errors.RaiseException, match="never changed"):  # a marked row is fixed
        env.execute(f"UPDATE chunk SET text = 'back' {where}", pk)
    with pytest.raises(psycopg.errors.RaiseException, match="never changed"):
        env.execute(f"DELETE FROM chunk {where}", pk)
    with pytest.raises(psycopg.errors.RaiseException, match="not born erased"):
        env.execute("INSERT INTO chunk (book, content_id, profile_id, path, ordinal, start_char, end_char, text, "
                    "instruction, tsv, erasure) SELECT book, content_id, profile_id, 'neu', 0, 0, 1, '', false, "
                    "''::tsvector, %s FROM chunk LIMIT 1", (seq,))


def test_an_import_with_a_smaller_package_but_a_diff_or_findings_left_is_not_marked(env, key):
    seq = _record(env, key)
    env.execute("INSERT INTO package_import (status, package, findings, diff, manifest) "
                "VALUES ('rejected', %s, '[{}]', '[]', %s)", (FULL, Jsonb(MANIFEST)))
    for left in ("findings = '[{}]', diff = NULL", "findings = '[]', diff = '[]'"):
        with pytest.raises(psycopg.errors.RaiseException, match="cleared"):
            env.execute(f"UPDATE package_import SET erasure = %s, package = %s, {left}", (seq, CLEAN))


@pytest.mark.parametrize("package, clean", [
    (CLEAN, True), (b"", True), (bytes(1024), True),
    (FULL, False),                                              # a content member is still in the tar
    (tar_of({"MANIFEST.json": b"{}", "other.md": b"x"}), False),   # a member of another name
    (tar_of({"MANIFEST.json": b"{}"}, trailing=b"x" * 512), False),   # bytes after the end of the archive
    (tar_of({"MANIFEST.json": b"{}"})[:-1], False),             # not whole blocks
    (tar_of({"MANIFEST.json": b'{"book": "alfa"}', "MANIFEST.sig": b"AyseYilmaz"}), False),  # text in the sig
    (tar_of({"MANIFEST.json": b'{"book": "beta"}', "MANIFEST.sig": SIG}), False),  # not the manifest of the row
    (tar_of({"MANIFEST.json": b'{"book": "alfa"}'}, uname="ayse"), False),  # text in a header field
    (CLEAN[:600] + b"x" + CLEAN[601:], False),  # a byte in the padding of the manifest
    (b"\x01", False)])
def test_an_import_package_counts_as_cleared_only_when_it_holds_no_content_member(env, key, package, clean):
    seq = _record(env, key)
    env.execute("INSERT INTO package_import (status, package, manifest) VALUES ('rejected', %s, %s)",
                (FULL, Jsonb(MANIFEST)))
    sql = "UPDATE package_import SET erasure = %s, package = %s"
    if clean:
        env.execute(sql, (seq, package))
        assert env.execute("SELECT erasure FROM package_import").fetchone() == (seq,)
    else:
        with pytest.raises(psycopg.errors.RaiseException, match="cleared"):
            env.execute(sql, (seq, package))


def test_a_table_with_erased_rows_is_not_truncated(env, key):
    seq = _record(env, key)
    env.execute("INSERT INTO answer (id, correlation_id, principal, question, status, body) "
                "VALUES ('a1', 'c', 'user:x', 'q', 'answered', 'text')")
    env.execute("TRUNCATE answer CASCADE")  # nothing is erased yet: the guard stays out of the way
    env.execute("INSERT INTO answer (id, correlation_id, principal, question, status, body) "
                "VALUES ('a1', 'c', 'user:x', 'q', 'answered', 'text')")
    env.execute("UPDATE answer SET erasure = %s, body = NULL", (seq,))
    with pytest.raises(psycopg.errors.RaiseException, match="never truncated"):
        env.execute("TRUNCATE answer CASCADE")


def test_a_note_an_answer_and_an_import_are_marked_only_while_cleared(env, key):
    seq = _record(env, key)
    ref = propose(env, mcp(), text="a note to erase")["ref"]
    env.execute("INSERT INTO answer (id, correlation_id, principal, question, status, body) "
                "VALUES ('a1', 'c', 'user:x', 'q', 'answered', 'text')")
    env.execute("INSERT INTO package_import (status, package, findings, diff, manifest) "
                "VALUES ('rejected', %s, '[{}]', '[]', %s)", (FULL, Jsonb(MANIFEST)))
    cases = [
        ("note", "id = %s", ref.split("@")[1], "body = '[erased]', tsv = NULL, search = false, ai_input = false, "
                                                 "options = NULL, choice = NULL"),
        ("answer", "id = %s", "a1", "body = NULL"),
        ("package_import", "id = %s", env.execute("SELECT id FROM package_import").fetchone()[0],
         "package = '\\x" + CLEAN.hex() + "', findings = '[]', diff = NULL")]
    for table, where, ident, cleared in cases:
        with pytest.raises(psycopg.errors.RaiseException, match="cleared"):
            env.execute(f"UPDATE {table} SET erasure = %s WHERE {where}", (seq, ident))
        env.execute(f"UPDATE {table} SET erasure = %s, {cleared} WHERE {where}", (seq, ident))
        with pytest.raises(psycopg.errors.RaiseException, match="never changed"):
            env.execute(f"UPDATE {table} SET erasure = NULL WHERE {where}", (ident,))
        with pytest.raises(psycopg.errors.RaiseException, match="never changed"):
            env.execute(f"DELETE FROM {table} WHERE {where}", (ident,))


# --- verify (N9) ----------------------------------------------------------------------------------------------

def test_verify_accepts_a_chain_and_an_empty_one(conn, key):
    assert erasure.verify(conn, key.public_key()) == {"ok": True, "records": 0, "signatures": "checked",
                                                      "first_bad_seq": None, "problem": None}
    chain(conn, key, 3)
    out = erasure.verify(conn, key.public_key())
    assert out["ok"] and out["records"] == 3
    out = erasure.verify(conn)  # no key: the links and hashes are checked, the signatures are not
    assert out["ok"] and out["signatures"].startswith("not checked")


@pytest.mark.parametrize("tamper, bad_index, problem", [
    ("UPDATE erasure SET summary = '{\"digests\": 9}' WHERE seq = %s", 1, "hash"),
    ("UPDATE erasure SET request_ref = 'OTHER-1' WHERE seq = %s", 1, "hash"),
    ("UPDATE erasure SET prev = decode(repeat('11', 32), 'hex') WHERE seq = %s", 1, "chain"),
    ("DELETE FROM erasure_item WHERE erasure = %s", 1, "hash"),
    ("UPDATE erasure_item SET ref = repeat('e', 64) WHERE erasure = %s", 1, "hash"),
])
def test_verify_finds_a_changed_record(conn, key, tamper, bad_index, problem):
    seqs = chain(conn, key, 3)
    owner(conn, tamper, seqs[bad_index])
    out = erasure.verify(conn, key.public_key())
    assert not out["ok"] and out["first_bad_seq"] == seqs[bad_index] and out["problem"].startswith(problem)


def test_verify_finds_a_deleted_record(conn, key):
    seqs = chain(conn, key, 3)
    owner(conn, "DELETE FROM erasure_item WHERE erasure = %s", seqs[1])
    owner(conn, "DELETE FROM erasure WHERE seq = %s", seqs[1])
    out = erasure.verify(conn, key.public_key())
    assert not out["ok"] and out["first_bad_seq"] == seqs[2] and out["problem"].startswith("chain")


def test_verify_finds_a_deleted_first_record(conn, key):
    seqs = chain(conn, key, 2)
    owner(conn, "DELETE FROM erasure_item WHERE erasure = %s", seqs[0])
    owner(conn, "DELETE FROM erasure WHERE seq = %s", seqs[0])
    assert erasure.verify(conn)["first_bad_seq"] == seqs[1]


def test_verify_finds_a_record_put_between_two(conn, key):
    first, first_hash = add_record(conn, erasure.GENESIS, key, 1)
    middle = conn.execute("SELECT nextval('memory_seq')").fetchone()[0]
    last, _ = add_record(conn, first_hash, key, 3)
    add_record(conn, first_hash, key, 2, seq=middle)  # a well formed record that links to the first one
    out = erasure.verify(conn, key.public_key())
    assert not out["ok"] and out["first_bad_seq"] == last and out["problem"].startswith("chain")


def test_verify_finds_a_wrong_key(conn, key, tmp_path):
    chain(conn, key, 2)
    other = new_key(tmp_path / "o.pem")
    out = erasure.verify(conn, other.public_key())
    assert not out["ok"] and out["problem"].startswith("signature")


def test_verify_finds_a_forged_signature_under_the_right_signer(conn, key, tmp_path):
    seqs = chain(conn, key, 1)
    forged = bytes(64)
    owner(conn, "UPDATE erasure SET signature = %s WHERE seq = %s", forged, seqs[0])
    out = erasure.verify(conn, key.public_key())
    assert not out["ok"] and out["first_bad_seq"] == seqs[0] and out["problem"].startswith("signature")


# --- plan -----------------------------------------------------------------------------------------------------

@pytest.fixture
def two_books(conn, okf_dir):
    """The same files in two books: one digest, two books (a shared blob)."""
    for slug in ("alfa", "beta"):
        catalog.publish(conn, book=slug, title=slug, files=read_source(okf_dir), policy=POLICY,
                        profile=profiles.spec("chunked"))
    return conn


def digest_of(conn, book, path):
    return conn.execute("SELECT e->>'sha256' FROM content_version c, jsonb_array_elements(c.manifest) e "
                        "WHERE c.book = %s AND e->>'path' = %s", (book, path)).fetchone()[0]


def tables_state(conn):
    names = [r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")]
    return {n: conn.execute(f'SELECT count(*) FROM "{n}"').fetchone()[0] for n in names}


def test_a_plan_lists_every_book_that_holds_the_digest(two_books):
    for slug in ("alfa", "beta"):
        authz.grant(two_books, f"book:{slug}", "curate", CURATOR)
    digest = digest_of(two_books, "alfa", "index.md")
    out = erasure.plan(two_books, by=CURATOR, digests=[digest])
    assert out["digests"] == [digest] and {f["book"] for f in out["files"]} == {"alfa", "beta"}
    assert {f["path"] for f in out["files"]} == {"index.md"}
    assert out["counts"]["blob"] == 1 and out["counts"]["chunk"] >= 2
    assert out["review"] == [] and out["notes"] == [] and out["answers"] == []
    assert {w["book"] for w in out["warnings"]} == {"alfa", "beta"}  # both are current versions


def test_file_and_version_scopes_resolve_to_digests(two_books):
    for slug in ("alfa", "beta"):
        authz.grant(two_books, f"book:{slug}", "curate", CURATOR)
    content = two_books.execute("SELECT current_content FROM book WHERE slug = 'alfa'").fetchone()[0]
    by_file = erasure.plan(two_books, by=CURATOR, files=[f"alfa/politika/veri-saklama.md@{content}"])
    assert by_file["digests"] == [digest_of(two_books, "alfa", "politika/veri-saklama.md")]
    by_version = erasure.plan(two_books, by=CURATOR, versions=[f"alfa@{content}"])
    assert len(by_version["digests"]) == 3 and len(by_version["files"]) == 6
    again = erasure.plan(two_books, by=CURATOR, versions=[f"alfa@{content}"])
    assert again["plan_digest"] == by_version["plan_digest"] != by_file["plan_digest"]
    with pytest.raises(ValueError, match="no such file"):
        erasure.plan(two_books, by=CURATOR, files=[f"alfa/nope.md@{content}"])


def test_a_plan_is_read_only_and_shows_no_content(two_books):
    for slug in ("alfa", "beta"):
        authz.grant(two_books, f"book:{slug}", "curate", CURATOR)
    texts = [r[0] for r in two_books.execute("SELECT text FROM chunk")]
    blobs = [bytes(r[0]).decode() for r in two_books.execute("SELECT data FROM blob")]
    before = tables_state(two_books)
    content = two_books.execute("SELECT current_content FROM book WHERE slug = 'alfa'").fetchone()[0]
    out = json.dumps(erasure.plan(two_books, by=CURATOR, versions=[f"alfa@{content}"]), ensure_ascii=False)
    assert tables_state(two_books) == before
    assert all(t[:40] not in out for t in texts + blobs if len(t.strip()) > 40)


def test_a_person_without_curate_on_one_touched_book_is_refused_and_no_book_is_named(two_books):
    authz.grant(two_books, "book:alfa", "curate", CURATOR)  # no curate on beta, which holds the same digest
    digest = digest_of(two_books, "alfa", "index.md")
    before = tables_state(two_books)
    with pytest.raises(PermissionError) as refused:
        erasure.plan(two_books, by=CURATOR, digests=[digest])
    assert "alfa" not in str(refused.value) and "beta" not in str(refused.value)
    content = two_books.execute("SELECT current_content FROM book WHERE slug = 'beta'").fetchone()[0]
    with pytest.raises(PermissionError) as named:  # naming the book does not tell it apart from a missing file
        erasure.plan(two_books, by=CURATOR, files=[f"beta/nope.md@{content}"])
    assert str(named.value) == str(refused.value)
    assert tables_state(two_books) == before


@pytest.mark.parametrize("by", ["agent:kobra-7", "role:ekip#member", "ayse", "", "user:UPPER"])
def test_an_erasure_is_ordered_by_a_person(two_books, by):
    for slug in ("alfa", "beta"):
        authz.grant(two_books, f"book:{slug}", "curate", CURATOR)
    with pytest.raises(ValueError, match="person"):
        erasure.plan(two_books, by=by, digests=[digest_of(two_books, "alfa", "index.md")])


def test_a_derived_note_is_erased_whole_and_a_citing_note_goes_to_review(env):
    authz.grant(env, "book:kitap", "curate", CURATOR)
    authz.grant(env, f"book:{J}", "curate", CURATOR)
    passage = handle(env, "kitap")
    path = passage.split("/", 2)[2].rsplit("#", 1)[0]
    root = propose(env, mcp(), text="derived from the passage", links=[{"type": "derived_from", "ref": passage}])["ref"]
    child = propose(env, mcp(), text="derived from the derived note", links=[{"type": "derived_from", "ref": root}])["ref"]
    cites = propose(env, mcp(), text="only cites the passage", citations=[passage])["ref"]
    unrelated = propose(env, mcp(), text="unrelated note")["ref"]
    out = erasure.plan(env, by=CURATOR, digests=[digest_of(env, "kitap", path)])
    ids = lambda refs: sorted(r.split("@")[1] for r in refs)  # noqa: E731
    assert out["notes"] == ids([root, child]) and out["counts"]["note"] == 2
    assert [r["ref"] for r in out["review"]] == ids([cites]) and unrelated.split("@")[1] not in out["notes"]
    # an erased note named on its own pulls its derivatives in; its book is a touched book
    solo = erasure.plan(env, by=CURATOR, notes=[root])
    assert solo["notes"] == ids([root, child]) and solo["files"] == []
    env.execute("UPDATE grant_tuple SET revoked_at = now() WHERE object = %s AND relation = 'curate'", (f"book:{J}",))
    with pytest.raises(PermissionError):
        erasure.plan(env, by=CURATOR, digests=[digest_of(env, "kitap", path)])


def test_an_answer_that_used_the_passage_is_listed(env):
    authz.grant(env, "book:kitap", "curate", CURATOR)
    passage = handle(env, "kitap")
    book, rest = passage.split("@")
    content_id, profile_id, path_ord = rest.split("/", 2)
    path = path_ord.rsplit("#", 1)[0]
    source = {"book": book, "content_id": content_id, "profile_id": profile_id, "path": path, "ordinal": 0}
    env.execute("INSERT INTO answer (id, correlation_id, principal, question, status, body, sources, source_books) "
                "VALUES ('a1', 'c', 'user:x', 'q', 'answered', 'text', %s, '{kitap}')", (Jsonb([source]),))
    env.execute("INSERT INTO answer (id, correlation_id, principal, question, status, body) "
                "VALUES ('a2', 'c', 'user:x', 'q', 'answered', 'text')")
    out = erasure.plan(env, by=CURATOR, digests=[digest_of(env, "kitap", path)])
    assert out["answers"] == ["a1"] and out["counts"]["answer"] == 1
    assert erasure.plan(env, by=CURATOR, answers=["a1"])["answers"] == ["a1"]
    with pytest.raises(PermissionError) as missing:  # a missing answer and a missing right look the same
        erasure.plan(env, by=CURATOR, answers=["zzz"])
    with pytest.raises(PermissionError) as unauthorised:
        erasure.plan(env, by="user:niemand", answers=["a1"])
    assert str(missing.value) == str(unauthorised.value) == erasure.REFUSED


# --- the commands ---------------------------------------------------------------------------------------------

@pytest.fixture
def owner_cli(conn, monkeypatch):
    monkeypatch.setenv(dbmod.CURATOR_DSN_ENV, os.environ[TEST_DSN_ENV])
    monkeypatch.delenv(signing.KEY_ENV, raising=False)


def test_erase_plan_command(two_books, owner_cli, capsys):
    for slug in ("alfa", "beta"):
        authz.grant(two_books, f"book:{slug}", "curate", CURATOR)
    digest = digest_of(two_books, "alfa", "index.md")
    assert cli.main(["erase", "plan", "--by", CURATOR, "--digest", digest]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["digests"] == [digest] and len(out["plan_digest"]) == 64
    assert cli.main(["erase", "plan", "--by", "agent:x", "--digest", digest]) == 2
    assert "person" in capsys.readouterr().err
    authz.grant(two_books, "book:alfa", "curate", "user:andere")
    assert cli.main(["erase", "plan", "--by", "user:andere", "--digest", digest]) == 3
    err = capsys.readouterr().err
    assert err.startswith("denied:") and "alfa" not in err and "beta" not in err


def test_erase_verify_command(conn, key, owner_cli, monkeypatch, tmp_path, capsys):
    chain(conn, key, 2)
    monkeypatch.setenv(signing.KEY_ENV, str(tmp_path / "k.pem"))
    assert cli.main(["erase", "verify"]) == 0
    assert json.loads(capsys.readouterr().out)["signatures"] == "checked"
    other = tmp_path / "o.pem"
    signing.generate(other)
    monkeypatch.setenv(signing.KEY_ENV, str(other))
    assert cli.main(["erase", "verify"]) == 1
    assert json.loads(capsys.readouterr().out)["problem"].startswith("signature")
    monkeypatch.delenv(signing.KEY_ENV)  # no key: verify does not pass for less than it checks
    assert cli.main(["erase", "verify"]) == 2
    assert signing.KEY_ENV in capsys.readouterr().err
    assert cli.main(["erase", "verify", "--links-only"]) == 0
    assert json.loads(capsys.readouterr().out)["signatures"].startswith("not checked")


def test_a_skill_folder_and_kept_runbook_feedback_are_counted(conn, tmp_path):
    skill = tmp_path / "skills" / "ozet"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: ozet\ndescription: summarises things\n---\nBody of the skill.\n")
    catalog.publish(conn, book="alfa", title="alfa", files=read_source(tmp_path), policy=POLICY,
                    profile=profiles.spec("chunked"))
    authz.grant(conn, "book:alfa", "curate", CURATOR)
    content, = conn.execute("SELECT current_content FROM book WHERE slug = 'alfa'").fetchone()
    assert conn.execute("SELECT count(*) FROM skill_frontmatter").fetchone()[0] == 1
    path = "skills/ozet/SKILL.md"
    out = erasure.plan(conn, by=CURATOR, files=[f"alfa/{path}@{content}"])
    assert out["counts"]["skill_frontmatter"] == 1 and out["counts"]["chunk"] >= 1
    assert "runbook_feedback" not in out["counts"]


FEEDBACK_TABLE = """CREATE TABLE runbook_feedback (id bigserial PRIMARY KEY, correlation_id text NOT NULL, book text NOT NULL,
    content_id text NOT NULL, path text NOT NULL, outcome text NOT NULL, principal text NOT NULL, note text,
    FOREIGN KEY (book, content_id) REFERENCES content_version(book, id))"""  # as 008, the columns that matter here


def test_kept_runbook_feedback_gets_the_mark_and_is_counted(conn, okf_dir, monkeypatch):  # 047 drops the empty table only
    monkeypatch.setattr(erasure, "of_digests", lambda *a: {})  # publishes into a schema before 055: no erasure table yet
    conn.execute("DROP SCHEMA public CASCADE")
    conn.execute("CREATE SCHEMA public")
    conn.execute("CREATE TABLE schema_migration (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
    for script in _scripts():
        if script.name >= "055":
            break
        conn.execute(script.read_text())
        conn.execute("INSERT INTO schema_migration (name) VALUES (%s)", (script.name,))
    catalog.publish(conn, book="alfa", title="alfa", files=read_source(okf_dir), policy=POLICY,
                    profile=profiles.spec("chunked"))
    content, = conn.execute("SELECT current_content FROM book WHERE slug = 'alfa'").fetchone()
    conn.execute(FEEDBACK_TABLE)
    conn.execute("INSERT INTO runbook_feedback (correlation_id, book, content_id, path, outcome, principal, note) "
                 "VALUES ('c', 'alfa', %s, 'runbook/yedek-geri-yukleme.md', 'failed', 'user:x', 'secret remark')",
                 (content,))
    dbmod.migrate(conn)
    assert conn.execute("SELECT erasure FROM runbook_feedback").fetchone() == (None,)
    authz.grant(conn, "book:alfa", "curate", CURATOR)
    out = erasure.plan(conn, by=CURATOR, files=[f"alfa/runbook/yedek-geri-yukleme.md@{content}"])
    assert out["counts"]["runbook_feedback"] == 1


def test_a_plan_tells_nothing_about_what_lies_outside_the_books_of_the_caller(env):
    nobody = "user:niemand"  # holds curate nowhere
    scope = {"by": nobody, "digests": ["0" * 64]}  # a digest that nothing lists
    with pytest.raises(PermissionError) as empty:
        erasure.plan(env, **scope)
    propose(env, mcp(), text="a note in a journal of another team", citations=[handle(env, "kitap")])
    env.execute("INSERT INTO package_import (status, package, reasons) VALUES ('rejected', '\\x01', '[\"x\"]')")
    env.execute("INSERT INTO access_event (correlation_id, principal, action, object, mode, allowed, reason) "
                "VALUES ('c', 'user:x', 'read', 'book:kitap', 'read', true, 'r')")
    with pytest.raises(PermissionError) as again:
        erasure.plan(env, **scope)
    passage = handle(env, "kitap")  # a digest that a book lists: the same refusal, so nothing tells the two apart
    path = passage.split("/", 2)[2].rsplit("#", 1)[0]
    with pytest.raises(PermissionError) as listed:
        erasure.plan(env, by=nobody, digests=[digest_of(env, "kitap", path)])
    assert str(empty.value) == str(again.value) == str(listed.value) == erasure.REFUSED


def test_verify_reads_one_snapshot(conn, key, monkeypatch):
    chain(conn, key, 2)
    levels = []
    real = erasure.record_hash
    monkeypatch.setattr(erasure, "record_hash", lambda *a: levels.append(
        conn.execute("SHOW transaction_isolation").fetchone()[0]) or real(*a))
    assert erasure.verify(conn, key.public_key())["ok"] and set(levels) == {"repeatable read"}


def test_the_app_role_cannot_set_the_mark_even_on_a_cleared_row(db, key):
    seq = chain(db, key, 1)[0]
    db.execute("INSERT INTO package_import (status, package, manifest) VALUES ('rejected', %s, %s)",
               (FULL, Jsonb(MANIFEST)))
    # the app role may update this table (the deploy grants give it UPDATE), so only the trigger stands in the way
    refused(db, "UPDATE package_import SET erasure = %s, package = %s", (seq, CLEAN), role=APP,
            error=psycopg.errors.RaiseException, match="only the owner")
    run(db, "UPDATE package_import SET erasure = %s, package = %s", (seq, CLEAN))  # the owner may


def test_plan_reads_one_snapshot(two_books, monkeypatch):
    for slug in ("alfa", "beta"):
        authz.grant(two_books, f"book:{slug}", "curate", CURATOR)
    levels = []
    real = erasure._count
    monkeypatch.setattr(erasure, "_count", lambda c, *a: levels.append(
        c.execute("SHOW transaction_isolation").fetchone()[0]) or real(c, *a))
    erasure.plan(two_books, by=CURATOR, digests=[digest_of(two_books, "alfa", "index.md")])
    assert levels and set(levels) == {"repeatable read"}


def test_a_digest_that_only_a_received_package_lists_is_planned_through_its_book(two_books):
    authz.grant(two_books, "book:alfa", "curate", CURATOR)
    digest = "ab" * 32
    two_books.execute("INSERT INTO package_import (status, book, package, manifest) VALUES ('verified', 'alfa', '', %s)",
                      (Jsonb({"files": [{"path": "neu.md", "sha256": digest, "size": 1}]}),))
    out = erasure.plan(two_books, by=CURATOR, digests=[digest])
    assert out["imports"] != [] and out["files"] == [] and out["counts"]["package_import"] == 1
    two_books.execute("INSERT INTO package_import (status, book, package, manifest) VALUES ('verified', 'beta', '', %s)",
                      (Jsonb({"files": [{"path": "neu.md", "sha256": "cd" * 32, "size": 1}]}),))
    with pytest.raises(PermissionError):  # the book of that package is not one of the caller's
        erasure.plan(two_books, by=CURATOR, digests=["cd" * 32])


def test_a_package_without_a_book_cannot_be_planned_by_anyone(two_books):
    digest = "ef" * 32
    two_books.execute("INSERT INTO package_import (status, package, manifest) VALUES ('verified', '', %s)",
                      (Jsonb({"files": [{"path": "neu.md", "sha256": digest, "size": 1}]}),))
    for who in ("user:niemand", CURATOR):
        authz.grant(two_books, "book:alfa", "curate", who)
        with pytest.raises(PermissionError) as refused:
            erasure.plan(two_books, by=who, digests=[digest])
        assert str(refused.value) == erasure.REFUSED
