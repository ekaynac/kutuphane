"""D89 (#271, S3): `erase run` for files, digests, versions, answers and imports. N1-N5 and N12 end to end through the run
(not by hand-made marks), N6 no residue, N8 the record holds no content, N9 no key, N10 consistency and races."""
import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import threading
import time

import psycopg
import pytest

from conftest import TEST_DSN_ENV, licensed
from kutuphane import answers, authz, catalog, cli, erasure, gate, jobs, packages, profiles, search, server, signing
from kutuphane import db as dbmod
from kutuphane.gate import Actor
from kutuphane.source import read_source
from test_answers import fake  # noqa: F401 (a fixture)
from test_curation_db import APP, db, run  # noqa: F401 (db is a fixture: the app role and its grants)
from test_erasure import CURATOR, POLICY, digest_of, new_key, owner, tables_state, tar_of  # noqa: F401
from test_erasure import _scripts, FEEDBACK_TABLE, chain, key, owner_cli  # noqa: F401 (key, owner_cli: fixtures)
from test_erasure_readers import POLICY_FILE, QUESTION, RUNBOOK, add_vectors, blocked_while_locked, content_id, passage
from test_erasure_readers import stored_answer
from test_notes import J, LOCAL, U, env, handle, mcp, propose  # noqa: F401 (env is a fixture)

BY = CURATOR
NEEDLE = "Mavisehir"


def dsn():
    return os.environ[TEST_DSN_ENV]


@pytest.fixture
def run_env(env):
    authz.grant(env, "book:kitap", "curate", BY)
    return env


def scope_of(conn, path=RUNBOOK):
    return {"files": [f"kitap/{path}@{content_id(conn)}"]}


def erase(conn, key, *, plan=None, basis="kvkk_m7", request_ref="TICKET-1", by=BY, **scope):
    plan = plan or erasure.plan(conn, by=by, **scope)["plan_digest"]
    return erasure.run(conn, key, by=by, plan_digest=plan, basis=basis, request_ref=request_ref, **scope)


# --- N1-N5, N12 through `erase run` ------------------------------------------------------------------------------

def test_a_run_removes_a_file_from_search_citations_and_the_file_list(run_env, key):
    env = run_env
    add_vectors(env, RUNBOOK)
    vector = search.QueryVector("m", [0.1] * 1024)
    assert RUNBOOK in {h.citation.path for h in search.search(env, Actor(U), "doğrulanmış yedeği", vector=vector)}
    gone, live = passage(env, RUNBOOK), passage(env, POLICY_FILE)
    digest = digest_of(env, "kitap", RUNBOOK)
    out = erase(env, key, **scope_of(env))
    assert out["changed"] and out["erasure"].startswith("er_") and out["vacuum"] == "ok"
    assert out["counts"]["blob"] == 1 and out["counts"]["chunk"] >= 1 and out["counts"]["chunk_vector"] >= 1
    for query in ("doğrulanmış yedeği", "bakım kipine"):
        assert RUNBOOK not in {h.citation.path for h in search.search(env, Actor(U), query, vector=vector)}
    assert POLICY_FILE in {h.citation.path for h in search.search(env, Actor(U), "erişim kayıtları", vector=vector)}
    with pytest.raises(gate.Erased) as caught:
        server.op_citation(dsn(), Actor(U), gone)
    assert caught.value.erasure == out["erasure"]
    assert server.op_citation(dsn(), Actor(U), live)  # a file that stayed is read as before
    with pytest.raises(gate.Erased):
        server.op_file(dsn(), Actor(U), "kitap", content_id(env), RUNBOOK)
    entry = {f["path"]: f for f in server.op_book_files(dsn(), Actor(U), "kitap")["files"]}[RUNBOOK]
    assert entry["erased"] is True and entry["passages"] == 0
    assert env.execute("SELECT count(*) FROM blob WHERE sha256 = %s", (digest,)).fetchone()[0] == 0
    assert env.execute("SELECT count(*) FROM chunk_vector WHERE path = %s", (RUNBOOK,)).fetchone()[0] == 0
    assert env.execute("SELECT count(*) FROM chunk WHERE path = %s AND erasure IS NULL", (RUNBOOK,)).fetchone()[0] == 0
    assert env.execute("SELECT kind, ref FROM erasure_item").fetchall() == [("digest", digest)]
    assert erasure.verify(env, key.public_key())["ok"]


def test_a_run_clears_an_answer_that_used_the_file_and_the_job_result_with_it(run_env, key, fake):
    env = run_env
    aid = stored_answer(env, fake)
    out = erase(env, key, **scope_of(env, POLICY_FILE))
    assert out["counts"]["answer"] == 1
    shown = answers.reopen(env, Actor(U), aid)
    assert shown["body"] is None and shown["question"] == QUESTION and shown["erased"]["erasure"] == out["erasure"]
    assert shown["evidence"][0]["text"] is None
    assert env.execute("SELECT body, erasure IS NOT NULL FROM answer WHERE id = %s", (aid,)).fetchone() == (None, True)
    (item,) = env.execute("SELECT sha256 FROM erasure_item WHERE kind = 'answer'").fetchone()
    assert item is not None and len(bytes(item)) == 32  # the hash of the erased body stays (decision 3)


def test_an_answer_can_be_named_on_its_own(run_env, key, fake):
    aid = stored_answer(run_env, fake)
    out = erase(run_env, key, answers=[aid])
    assert out["counts"]["answer"] == 1 and out["counts"]["chunk"] == 0
    assert run_env.execute("SELECT body FROM answer WHERE id = %s", (aid,)).fetchone() == (None,)


def test_nothing_comes_back_after_a_run(run_env, key, okf_dir, tmp_path):
    env = run_env
    digest = digest_of(env, "kitap", RUNBOOK)
    out = erase(env, key, **scope_of(env))
    with pytest.raises(ValueError, match=rf"{RUNBOOK}.*erased \({out['erasure']}\)"):  # ingest
        catalog.publish(env, book="neu", title="neu", files=read_source(licensed(okf_dir)), policy=LOCAL,
                        profile=profiles.spec("chunked"))
    assert env.execute("SELECT count(*) FROM blob WHERE sha256 = %s", (digest,)).fetchone()[0] == 0
    with pytest.raises(ValueError, match=r"1 file\(s\) erased"):  # export
        packages.export(env, "kitap", new_key(tmp_path / "e.pem"))


def test_a_received_package_with_the_erased_file_is_not_kept(run_env, key, tmp_path):
    env = run_env
    info = signing.generate(tmp_path / "pkg.key")
    private = signing.load_private(tmp_path / "pkg.key")
    packages.trust(env, open(info["public_key"], "rb").read(), expected_fingerprint=info["fingerprint"], name="A",
                   by="user:admin")
    package = packages.export(env, "kitap", private)
    out = erase(env, key, **scope_of(env))
    got = packages.receive(env, package)
    assert got["status"] == "rejected" and f"erased ({out['erasure']})" in got["reasons"][0]
    assert bytes(env.execute("SELECT package FROM package_import WHERE id = %s", (got["id"],)).fetchone()[0]) == b""


def test_a_run_needs_curate_on_every_touched_book_and_changes_nothing_otherwise(env, key, okf_dir):
    catalog.publish(env, book="zweit", title="zweit", files=read_source(licensed(okf_dir)), policy=LOCAL,
                    profile=profiles.spec("chunked"))
    authz.grant(env, "book:kitap", "curate", BY)
    digest = digest_of(env, "kitap", RUNBOOK)
    before = tables_state(env)
    with pytest.raises(PermissionError) as refused:
        erasure.run(env, key, by=BY, plan_digest="0" * 64, basis="kvkk_m7", request_ref="T-1", digests=[digest])
    assert "zweit" not in str(refused.value) and "kitap" not in str(refused.value)
    for by in ("agent:kobra-7", "role:ekip#member", "ayse"):
        with pytest.raises(ValueError, match="person"):
            erasure.run(env, key, by=by, plan_digest="0" * 64, basis="kvkk_m7", request_ref="T-1", digests=[digest])
    assert tables_state(env) == before


# --- N6: no residue ------------------------------------------------------------------------------------------------

JSONL_LINE = '{"note": "%s protokolü ikinci madde ve uzun bir açıklama metni burada"}\n'
SKILL = "---\nname: ozet\ndescription: %s özeti çıkarır\n---\nBody of the skill about %s.\n"


@pytest.fixture
def secret_book(conn, tmp_path):
    """A book whose every kind of file holds the needle: markdown, a JSONL record, a skill, a binary-ish text."""
    src = tmp_path / "gizli"
    (src / "skills" / "ozet").mkdir(parents=True)
    (src / "notlar.md").write_text(f"# Notlar\n\nBu belge {NEEDLE} sakininin kişisel verisini içerir. {NEEDLE.lower()}\n")
    (src / "kayit.jsonl").write_text((JSONL_LINE % NEEDLE) + (JSONL_LINE % NEEDLE.lower()))
    (src / "skills" / "ozet" / "SKILL.md").write_text(SKILL % (NEEDLE, NEEDLE))
    (src / "diger.md").write_text("# Diğer\n\nBunda kişisel veri yok; yalnızca bir yedek politikası var.\n")
    catalog.publish(conn, book="gizli", title="gizli", files=read_source(licensed(src)), policy=POLICY,
                    profile=profiles.spec("chunked"))
    authz.grant(conn, "book:gizli", "read", U)
    authz.grant(conn, "book:gizli", "curate", BY)
    return conn


def residue(conn, needle=NEEDLE) -> dict[str, int]:
    """{table.column: rows holding the needle} over every text, bytea, jsonb, json, tsvector and array column."""
    found = {}
    cols = conn.execute("SELECT table_name, column_name, data_type FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND data_type IN ('text', 'character varying', 'bytea', "
                        "'jsonb', 'json', 'tsvector', 'ARRAY', 'USER-DEFINED') ORDER BY 1, 2").fetchall()
    for table, column, kind in cols:
        if kind == "USER-DEFINED" and column not in ("tsv",):
            continue
        test = ("position(convert_to(%(n)s, 'UTF8') in {c}) > 0 OR position(convert_to(lower(%(n)s), 'UTF8') in {c}) > 0"
                if kind == "bytea" else "{c}::text ILIKE '%%' || %(n)s || '%%'")
        count = conn.execute(f'SELECT count(*) FROM "{table}" WHERE ' + test.format(c=f'"{column}"'),
                             {"n": needle}).fetchone()[0]
        if count:
            found[f"{table}.{column}"] = count
    return {**found, **statistics_residue(conn, needle)}


def statistics_residue(conn, needle=NEEDLE) -> dict[str, int]:
    """The planner statistics that hold the needle: every value array of `pg_statistic` and of the extended statistics,
    read as text (the test role is the owner), and `pg_stats` as the app role sees it."""
    found = {}
    sources = [("pg_statistic", f"stavalues{i}") for i in range(1, 6)]
    if conn.execute("SELECT to_regclass('pg_statistic_ext_data')").fetchone()[0]:
        sources += [("pg_statistic_ext_data", c) for c in ("stxdmcv::text", "stxdndistinct::text", "stxddependencies::text",
                                                           "stxdexpr::text")]
    for table, column in sources:
        expr = column if "::" in column else f"{column}::text"
        count = conn.execute(f"SELECT count(*) FROM {table} WHERE {expr} ILIKE '%%' || %s || '%%' OR {expr} ILIKE '%%' || "
                             "encode(convert_to(%s, 'UTF8'), 'hex') || '%%'", (needle, needle)).fetchone()[0]
        if count:
            found[f"{table}.{column}"] = count
    return found


def stats_seen_by_app(conn, needle=NEEDLE) -> int:
    """How many `pg_stats` rows of `chunk` show the needle in a most common value or element to the app role."""
    return run(conn, "SELECT count(*) FROM pg_stats WHERE tablename = 'chunk' AND (most_common_vals::text ILIKE "
                     "'%%' || %s || '%%' OR most_common_elems::text ILIKE '%%' || %s || '%%')",
               (needle, needle), role=APP)[0]


def dump_text(conn) -> str:
    """A plain dump of the data of every table: `pg_dump` when it can read this server, else COPY of each table."""
    if exe := shutil.which("pg_dump"):
        done = subprocess.run([exe, "--data-only", "--no-owner", dsn()], capture_output=True, text=True)
        if done.returncode == 0:
            return done.stdout
    parts = []
    for (table,) in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1").fetchall():
        with conn.cursor().copy(f'COPY "{table}" TO STDOUT') as copy:
            parts.extend(bytes(chunk).decode("utf-8", "replace") for chunk in copy)
    return "".join(parts)


def holds(text: str, needle=NEEDLE) -> int:
    hexed = needle.encode().hex(), needle.lower().encode().hex()
    return sum(text.count(n) for n in (needle, needle.lower(), *hexed, *(h.upper() for h in hexed)))


def test_no_residue_in_any_column_or_in_a_dump(secret_book, key, fake, tmp_path):
    env = secret_book
    fake.reply = f"{NEEDLE} bilgisi belgede yer alır [1]."
    result = answers.ask(env, fake.bridge(), Actor(U), f"{NEEDLE} sakini hakkında ne yazıyor?", model="qwen")
    assert result["status"] == "answered"
    # a package that failed verification keeps its bytes (no manifest to find it by) and a received one keeps a copy
    info = signing.generate(tmp_path / "pkg.key")
    private = signing.load_private(tmp_path / "pkg.key")
    packages.trust(env, open(info["public_key"], "rb").read(), expected_fingerprint=info["fingerprint"], name="A",
                   by="user:admin")
    package = packages.export(env, "gizli", private)
    good = packages.receive(env, package)["id"]
    broken = packages.receive(env, _tampered(package))
    assert broken["status"] == "rejected" and env.execute(
        "SELECT manifest IS NULL AND octet_length(package) > 0 FROM package_import WHERE id = %s", (broken["id"],)
    ).fetchone() == (True,)
    assert holds(dump_text(env)) and residue(env)  # the test sees the needle before the run
    # the answer keeps the question of the asker, which is the asker's data (plan §2): the question has no needle here
    env.execute("UPDATE answer SET question = 'bir soru'")
    version = f"gizli@{content_id(env, 'gizli')}"
    out = erase(env, key, versions=[version])
    assert out["counts"]["package_import"] == 2 and out["counts"]["answer"] == 1
    assert out["counts"]["skill_frontmatter"] == 1 and out["counts"]["record_value"] >= 1
    assert residue(env) == {}, residue(env)
    assert holds(dump_text(env)) == 0
    states = dict(env.execute("SELECT id, status FROM package_import").fetchall())
    assert states[good] == "rejected"  # a verified package of erased files can no longer be approved
    assert erasure.verify(env, key.public_key())["ok"]


def _tampered(package: bytes) -> bytes:
    """The same package with a signature that does not verify: it is stored with all its bytes and no manifest."""
    members = {}
    with tarfile.open(fileobj=io.BytesIO(package)) as tar:
        for m in tar:
            members[m.name] = tar.extractfile(m).read()
    members["MANIFEST.sig"] = b"B" * 86 + b"=="
    return tar_of(members)


# --- N8: the record holds no content -------------------------------------------------------------------------------

def test_the_record_and_the_external_copy_hold_no_substring_of_the_erased_content(secret_book, key, fake, tmp_path):
    env = secret_book
    fake.reply = f"{NEEDLE} bilgisi belgede yer alır [1]."
    answers.ask(env, fake.bridge(), Actor(U), f"{NEEDLE} sakini hakkında ne yazıyor?", model="qwen")
    texts = [bytes(env.execute("SELECT data FROM blob WHERE sha256 = %s", (d,)).fetchone()[0]).decode()
             for d in (digest_of(env, "gizli", "notlar.md"), digest_of(env, "gizli", "kayit.jsonl"))]
    texts.append(env.execute("SELECT body FROM answer").fetchone()[0])
    external = tmp_path / "erasures.jsonl"
    out = erase(env, key, versions=[f"gizli@{content_id(env, 'gizli')}"])
    assert erasure.sync_external(env, external) == 1
    everything = json.dumps(env.execute("SELECT to_jsonb(e) FROM erasure e").fetchall(), default=str) + \
        json.dumps(env.execute("SELECT to_jsonb(i) FROM erasure_item i").fetchall(), default=str) + external.read_text()
    assert NEEDLE.lower() not in everything.lower()
    words = {w.strip(".,;:()[]{}\"'#").lower() for t in texts for w in t.split()}
    leaked = sorted(w for w in words if len(w) >= 6 and w in everything.lower())
    assert leaked == [], leaked


@pytest.mark.parametrize("bad", ["Ayse Yilmaz", "ayse@example.com", "Ayşe", "x" * 81, "", "ticket 12", "a\nb"])
def test_a_request_reference_is_a_ticket_number_and_not_a_name_or_free_text(run_env, key, bad):
    digest = digest_of(run_env, "kitap", RUNBOOK)
    plan = erasure.plan(run_env, by=BY, digests=[digest])["plan_digest"]
    with pytest.raises(ValueError, match="request-ref"):
        erasure.run(run_env, key, by=BY, plan_digest=plan, basis="kvkk_m7", request_ref=bad, digests=[digest])
    assert run_env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 0


def test_the_basis_is_one_of_the_fixed_codes(run_env, key):
    digest = digest_of(run_env, "kitap", RUNBOOK)
    plan = erasure.plan(run_env, by=BY, digests=[digest])["plan_digest"]
    with pytest.raises(ValueError, match="basis"):
        erasure.run(run_env, key, by=BY, plan_digest=plan, basis="because ayse asked", request_ref="T-1",
                    digests=[digest])


# --- N9: no key, no run --------------------------------------------------------------------------------------------

def test_a_run_without_a_signing_key_is_refused_and_writes_nothing(run_env, owner_cli, monkeypatch, tmp_path, capsys):
    env = run_env
    digest = digest_of(env, "kitap", RUNBOOK)
    plan = erasure.plan(env, by=BY, digests=[digest])["plan_digest"]
    before = tables_state(env)
    with pytest.raises(ValueError, match="signing key"):
        erasure.run(env, None, by=BY, plan_digest=plan, basis="kvkk_m7", request_ref="T-1", digests=[digest])
    argv = ["erase", "run", "--by", BY, "--digest", digest, "--plan", plan, "--basis", "kvkk_m7", "--request-ref", "T-1"]
    monkeypatch.delenv(signing.KEY_ENV, raising=False)
    assert cli.main(argv) == 2 and signing.KEY_ENV in capsys.readouterr().err
    monkeypatch.setenv(signing.KEY_ENV, str(tmp_path / "missing.pem"))
    assert cli.main(argv) == 2
    assert tables_state(env) == before


# --- N10: consistency ----------------------------------------------------------------------------------------------

def test_the_same_plan_twice_changes_nothing_the_second_time(run_env, key):
    env = run_env
    scope = scope_of(env)
    plan = erasure.plan(env, by=BY, **scope)["plan_digest"]
    first = erase(env, key, plan=plan, **scope)
    after = tables_state(env)
    second = erase(env, key, plan=plan, request_ref="TICKET-2", **scope)
    assert first["changed"] and not second["changed"] and second["erasure"] == first["erasure"]
    assert tables_state(env) == after and env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 1
    assert second["vacuum"] == "ok"


def test_a_new_plan_over_what_is_already_erased_has_nothing_to_do(run_env, key):
    scope = scope_of(run_env)
    erase(run_env, key, **scope)
    again = erase(run_env, key, **scope)  # a fresh plan now finds nothing new
    assert not again["changed"] and again["erasure"] is None and run_env.execute(
        "SELECT count(*) FROM erasure").fetchone()[0] == 1


def test_a_second_run_of_a_wider_plan_erases_only_what_is_new(run_env, key):
    erase(run_env, key, **scope_of(run_env))
    out = erase(run_env, key, versions=[f"kitap@{content_id(run_env)}"])
    assert out["changed"] and out["counts"]["digest"] == len(
        run_env.execute("SELECT 1 FROM content_version v, jsonb_array_elements(v.manifest)").fetchall()) - 1
    assert run_env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 2
    assert erasure.verify(run_env, key.public_key())["ok"]


def test_a_changed_plan_is_refused_and_nothing_is_erased(run_env, key, fake):
    env = run_env
    scope = scope_of(env, POLICY_FILE)
    plan = erasure.plan(env, by=BY, **scope)["plan_digest"]
    stored_answer(env, fake)  # an answer that used the file appears after the plan was read
    before = tables_state(env)
    with pytest.raises(ValueError, match="plan changed"):
        erase(env, key, plan=plan, **scope)
    assert tables_state(env) == before


def test_an_open_ask_job_stops_the_run_until_it_ends(run_env, key):
    env = run_env
    scope = scope_of(env)
    job, _ = jobs.submit(env, Actor(U), QUESTION, search.Scope())
    before = tables_state(env)
    with pytest.raises(ValueError, match="ask job"):
        erase(env, key, **scope)
    assert tables_state(env) == before
    jobs.cancel(env, Actor(U), job["job_id"])
    assert erase(env, key, **scope)["changed"]


def test_an_ask_that_read_the_passage_before_the_run_cannot_store_its_answer_after_it(run_env, conn2, key, fake):
    env = run_env
    fake.reply = "Erişim kayıtları iki yıl saklanır [1]."
    calls = []

    def check():  # the second call is right before the answer is stored: the run commits in the other session
        calls.append(1)
        if len(calls) == 2:
            erase(conn2, key, **scope_of(conn2, POLICY_FILE))
    with pytest.raises(gate.Erased) as caught:
        answers.ask(env, fake.bridge(), Actor(U), QUESTION, model="qwen", check=check)
    assert caught.value.erasure == env.execute("SELECT id FROM erasure").fetchone()[0]
    assert env.execute("SELECT count(*) FROM answer").fetchone()[0] == 0


def test_a_job_that_read_the_passage_before_the_run_ends_failed_and_writes_no_answer(run_env, conn2, key, fake):
    env = run_env
    fake.reply = "Erişim kayıtları iki yıl saklanır [1]."
    job, _ = jobs.submit(env, Actor(U), QUESTION, search.Scope())
    claimed = jobs.claim(env)
    calls = []

    def ask(conn, actor, question, scope, check, commit):
        def hook():
            check()
            calls.append(1)
            if len(calls) == 2:  # the job is open now: the run is refused; cancel it as the operator would not, so
                with pytest.raises(ValueError, match="ask job"):  # the run waits for it to end
                    erase(conn2, key, **scope_of(conn2, POLICY_FILE))
                env.execute("UPDATE ask_job SET lease_until = now() - interval '1 second' WHERE id = %s",
                            (job["job_id"],))
                erase(conn2, key, **scope_of(conn2, POLICY_FILE))  # its lease ended: the job cannot write any more
        answers.ask(conn, fake.bridge(), actor, question, model="qwen", scope=scope, check=hook, commit=commit)
    jobs.run(env, dsn(), claimed, ask, lambda exc: str(exc))
    state = env.execute("SELECT status, answer_id FROM ask_job WHERE id = %s", (job["job_id"],)).fetchone()
    assert state[0] == "failed" and state[1] is None
    assert env.execute("SELECT count(*) FROM answer").fetchone()[0] == 0


def test_an_ingest_that_raced_the_run_fails_at_its_own_commit(run_env, conn2, key, okf_dir, monkeypatch):
    env = run_env
    files = read_source(licensed(okf_dir))
    monkeypatch.setattr(erasure, "of_digests", lambda *a: {})  # the check of the ingest ran before the run committed
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="not stored again"):
        with env.transaction():
            catalog.publish(env, book="neu", title="neu", files=files, policy=LOCAL, profile=profiles.spec("chunked"))
            monkeypatch.undo()
            # the open ingest holds its rows, so the VACUUM (FULL) of the run would wait for it: the vacuum is a step of
            # its own (the run waits for the transaction that touches the table, as it should)
            monkeypatch.setattr(erasure, "_vacuum", lambda *a: "ok")
            erase(conn2, key, **scope_of(conn2))
    assert env.execute("SELECT count(*) FROM chunk WHERE book = 'neu'").fetchone()[0] == 0
    assert env.execute("SELECT count(*) FROM blob WHERE sha256 = %s",
                       (digest_of(env, "kitap", RUNBOOK),)).fetchone()[0] == 0


def test_a_run_waits_for_the_erasure_lock_and_a_blocked_run_still_sees_what_committed_meanwhile(run_env, conn2, key):
    env = run_env
    scope = scope_of(env)
    plan = erasure.plan(env, by=BY, **scope)["plan_digest"]
    assert blocked_while_locked(conn2, lambda: erase(env, key, plan=plan, **scope))
    assert env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 1


def test_two_runs_of_one_plan_at_the_same_time_erase_once(run_env, conn2, key):
    env = run_env
    scope = scope_of(env)
    plan = erasure.plan(env, by=BY, **scope)["plan_digest"]
    results, errors = [], []

    def go(conn):
        try:
            results.append(erase(conn, key, plan=plan, **scope))
        except Exception as exc:  # noqa: BLE001 (reported below)
            errors.append(exc)
    threads = [threading.Thread(target=go, args=(c,)) for c in (env, conn2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors, errors
    assert sorted(r["changed"] for r in results) == [False, True]
    assert env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 1


def test_a_stored_answer_check_waits_behind_a_run_in_progress(run_env, conn2, key):
    sources = [{"book": "kitap", "content_id": content_id(run_env), "profile_id": "x", "path": POLICY_FILE,
                "ordinal": 0}]
    assert blocked_while_locked(conn2, lambda: erasure.sources_erased(run_env, sources))


# --- rejected and received packages --------------------------------------------------------------------------------

def test_a_verified_package_keeps_its_manifest_and_signature_and_loses_its_files(run_env, key, tmp_path):
    env = run_env
    info = signing.generate(tmp_path / "pkg.key")
    private = signing.load_private(tmp_path / "pkg.key")
    packages.trust(env, open(info["public_key"], "rb").read(), expected_fingerprint=info["fingerprint"], name="A",
                   by="user:admin")
    package = packages.export(env, "kitap", private)
    pid = packages.receive(env, package)["id"]
    out = erase(env, key, **scope_of(env))
    assert out["counts"]["package_import"] == 1
    status, kept, manifest, reasons, findings = env.execute(
        "SELECT status, package, manifest, reasons, findings FROM package_import WHERE id = %s", (pid,)).fetchone()
    members = packages._members(bytes(kept))
    assert sorted(members) == ["MANIFEST.json", "MANIFEST.sig"] and status == "rejected" and findings == []
    assert json.loads(members["MANIFEST.json"]) == manifest
    assert reasons[-1] == f"erased ({out['erasure']})"
    assert packages.manifest_sha256(bytes(kept))  # a signed act on the manifest still finds it
    assert env.execute("SELECT sha256 FROM erasure_item WHERE kind = 'import'").fetchone()[0] is not None


def test_a_package_that_failed_verification_has_its_bytes_cleared_too(run_env, key, tmp_path):
    env = run_env
    info = signing.generate(tmp_path / "pkg.key")
    private = signing.load_private(tmp_path / "pkg.key")
    broken = packages.receive(env, _tampered(packages.export(env, "kitap", private)))
    unrelated = packages.receive(env, b"not a tar at all")
    other = packages.receive(env, tar_of({"MANIFEST.json": b"{}", "content/x.md": b"nothing erased in here"}))
    assert info and broken["status"] == other["status"] == "rejected"
    kept = {r[0]: bytes(r[1]) for r in env.execute("SELECT id, package FROM package_import").fetchall()}
    assert all(kept[i] for i in (broken["id"], unrelated["id"], other["id"]))
    out = erase(env, key, **scope_of(env))
    now = {r[0]: (bytes(r[1]), r[2]) for r in env.execute("SELECT id, package, erasure FROM package_import").fetchall()}
    assert now[broken["id"]][0] == b"" and now[broken["id"]][1] is not None
    assert now[unrelated["id"]][0] == b"" and now[unrelated["id"]][1] is not None  # unreadable: cleared, fail closed
    assert now[other["id"]] == (kept[other["id"]], None)  # a readable package without erased bytes is left alone
    assert out["counts"]["package_import"] == 2
    assert env.execute("SELECT kind, count(*) FROM erasure_item GROUP BY 1 ORDER BY 1").fetchall() == [
        ("digest", 1), ("import", 2)]


# --- skills and kept feedback --------------------------------------------------------------------------------------

def test_a_skill_file_clears_its_frontmatter_and_scan(secret_book, key):
    env = secret_book
    path = "skills/ozet/SKILL.md"
    out = erase(env, key, files=[f"gizli/{path}@{content_id(env, 'gizli')}"])
    assert out["counts"]["skill_frontmatter"] == 1
    assert env.execute("SELECT skills, erasure IS NOT NULL FROM skill_frontmatter WHERE book = 'gizli'").fetchone() == (
        {}, True)
    assert env.execute("SELECT count(*) FROM skill_scan WHERE book = 'gizli' AND erasure IS NULL AND findings <> '[]'"
                       ).fetchone()[0] == 0


def test_kept_runbook_feedback_loses_its_note(conn, okf_dir, monkeypatch, key):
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
    authz.grant(conn, "book:alfa", "curate", BY)
    out = erase(conn, key, files=[f"alfa/runbook/yedek-geri-yukleme.md@{content}"])
    assert out["counts"]["runbook_feedback"] == 1
    assert conn.execute("SELECT note, erasure IS NOT NULL, outcome FROM runbook_feedback").fetchone() == (
        None, True, "failed")
    assert residue(conn, "secret remark") == {}


# --- notes arrive in S4 --------------------------------------------------------------------------------------------

def test_a_plan_that_would_erase_a_note_is_refused_until_notes_are_supported(run_env, key):
    env = run_env
    authz.grant(env, f"book:{J}", "curate", BY)
    ref = propose(env, mcp(), text="Retry loop hides timeouts", citations=[handle(env, "kitap")])["ref"]
    scope = {"notes": [ref]}
    before = tables_state(env)
    with pytest.raises(ValueError, match="notes"):
        erase(env, key, **scope)
    assert tables_state(env) == before


# --- the command ---------------------------------------------------------------------------------------------------

def argv_of(plan, *extra, scope=None):
    return ["erase", "run", "--by", BY, "--plan", plan, "--basis", "kvkk_m7", "--request-ref", "TICKET-7",
            *(scope or []), *extra]


def test_the_command_prints_the_record_and_the_counts_and_never_content(run_env, owner_cli, key, monkeypatch, tmp_path,
                                                                        capsys):
    env = run_env
    monkeypatch.setenv(signing.KEY_ENV, str(tmp_path / "k.pem"))
    scope = ["--file", f"kitap/{RUNBOOK}@{content_id(env)}"]
    plan = erasure.plan(env, by=BY, files=scope[1:])["plan_digest"]
    external = tmp_path / "erased.jsonl"
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real(fd))[1])
    assert cli.main(argv_of(plan, "--append-to", str(external), scope=scope)) == 0
    out = capsys.readouterr().out
    rid = env.execute("SELECT id FROM erasure").fetchone()[0]
    assert f"erasure: {rid}" in out and "vacuum: ok" in out and "chunk=" in out and "blob=1" in out
    assert "doğrulanmış" not in out and NEEDLE not in out
    assert stat.S_IMODE(external.stat().st_mode) == 0o600 and synced
    (line,) = external.read_text().splitlines()
    record = json.loads(line)
    assert record["id"] == rid and record["ordered_by"] == BY and record["items"][0]["kind"] == "digest"
    assert cli.main(argv_of(plan, "--append-to", str(external), scope=scope)) == 0  # the same plan again
    out = capsys.readouterr().out
    assert "already applied" in out and "nothing changed" in out and "vacuum: ok" in out
    assert len(external.read_text().splitlines()) == 1
    assert cli.main(["erase", "verify", "--external", str(external)]) == 0
    assert json.loads(capsys.readouterr().out)["external"] == "ok"


def test_the_command_writes_the_external_copy_that_a_failed_first_attempt_missed(run_env, owner_cli, key, monkeypatch,
                                                                                 tmp_path, capsys):
    env = run_env
    monkeypatch.setenv(signing.KEY_ENV, str(tmp_path / "k.pem"))
    scope = ["--file", f"kitap/{RUNBOOK}@{content_id(env)}"]
    plan = erasure.plan(env, by=BY, files=scope[1:])["plan_digest"]
    external = tmp_path / "erased.jsonl"
    real = erasure.sync_external
    monkeypatch.setattr(erasure, "sync_external", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    assert cli.main(argv_of(plan, "--append-to", str(external), scope=scope)) == 1
    assert "external copy" in capsys.readouterr().err and env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 1
    monkeypatch.setattr(erasure, "sync_external", real)
    assert cli.main(argv_of(plan, "--append-to", str(external), scope=scope)) == 0
    assert len(external.read_text().splitlines()) == 1


def test_an_unwritable_external_path_is_refused_before_anything_is_erased(run_env, owner_cli, key, monkeypatch, tmp_path,
                                                                          capsys):
    monkeypatch.setenv(signing.KEY_ENV, str(tmp_path / "k.pem"))
    scope = ["--file", f"kitap/{RUNBOOK}@{content_id(run_env)}"]
    plan = erasure.plan(run_env, by=BY, files=scope[1:])["plan_digest"]
    assert cli.main(argv_of(plan, "--append-to", str(tmp_path / "nope" / "e.jsonl"), scope=scope)) == 2
    assert run_env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 0


def test_verify_finds_a_missing_tail_with_the_external_copy(conn, key, owner_cli, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv(signing.KEY_ENV, str(tmp_path / "k.pem"))
    chain(conn, key, 3)
    external = tmp_path / "e.jsonl"
    assert erasure.sync_external(conn, external) == 3
    listed = erasure.external_records(external)
    assert erasure.verify(conn, key.public_key(), listed)["external"] == "ok"
    owner(conn, "DELETE FROM erasure_item WHERE erasure = (SELECT max(seq) FROM erasure)")
    owner(conn, "DELETE FROM erasure WHERE seq = (SELECT max(seq) FROM erasure)")
    assert erasure.verify(conn, key.public_key())["ok"]  # a cut chain is a valid chain: the limit of S1
    cut = erasure.verify(conn, key.public_key(), listed)
    assert not cut["ok"] and cut["problem"].startswith("tail") and cut["first_bad_seq"] is None
    assert cli.main(["erase", "verify", "--external", str(external)]) == 1
    assert json.loads(capsys.readouterr().out)["problem"].startswith("tail")
    external.write_text("not json\n")
    assert cli.main(["erase", "verify", "--external", str(external)]) == 2
    assert cli.main(["erase", "verify", "--external", str(tmp_path / "none.jsonl")]) == 2


def test_a_cut_tail_is_found_even_when_the_last_line_of_the_copy_is_an_older_record(conn, key):
    chain(conn, key, 3)
    first, second, third = [erasure.record_line(conn, r[0]) for r in conn.execute("SELECT id FROM erasure ORDER BY seq")]
    owner(conn, "DELETE FROM erasure_item WHERE erasure = (SELECT max(seq) FROM erasure)")
    owner(conn, "DELETE FROM erasure WHERE seq = (SELECT max(seq) FROM erasure)")
    # the copy lists the newest record before an older one (two runs that wrote in the wrong order): still found
    cut = erasure.verify(conn, key.public_key(), [third, second])
    assert not cut["ok"] and cut["problem"].startswith("tail")
    # a copy in another order than the chain, or with a record twice, is not good either
    assert erasure.verify(conn, key.public_key(), [second, first])["problem"].startswith("order")
    assert erasure.verify(conn, key.public_key(), [first, first])["problem"].startswith("order")
    assert erasure.verify(conn, key.public_key(), [first, second])["external"] == "ok"
    # the id is right and the body is not: the copy cannot be used to apply the record again
    for field, value in (("items", []), ("hash", "0" * 64), ("signature", "0" * 128), ("summary", {})):
        assert erasure.verify(conn, key.public_key(), [{**first, field: value}])["problem"].startswith("content")


def test_the_external_copy_holds_every_record_once_in_chain_order_whenever_it_is_written(run_env, key, tmp_path):
    env = run_env
    external = tmp_path / "e.jsonl"
    first = erase(env, key, **scope_of(env, RUNBOOK))
    second = erase(env, key, **scope_of(env, POLICY_FILE))  # the copy is written only now, after both runs
    assert erasure.sync_external(env, external) == 2 and erasure.sync_external(env, external) == 0
    a, b = (json.loads(x) for x in external.read_text().splitlines())
    assert (a["id"], b["id"]) == (first["erasure"], second["erasure"])
    assert b["prev"] == a["hash"] and a["prev"] == erasure.GENESIS.hex()
    assert a["signer"] == signing.fingerprint(key.public_key()) and len(bytes.fromhex(a["signature"])) == 64
    assert signing.verify(signing.raw_public(key.public_key()), bytes.fromhex(a["signature"]), bytes.fromhex(a["hash"]))
    assert stat.S_IMODE(external.stat().st_mode) == 0o600
    external.chmod(0o644)  # a copy that others can read is refused
    with pytest.raises(ValueError, match="no one else can read"):
        erasure.sync_external(env, external)


def test_a_failed_package_that_hides_the_file_after_the_end_of_the_archive_or_in_a_tar_inside_one_is_cleared(run_env,
                                                                                                          key):
    env = run_env
    data = bytes(env.execute("SELECT data FROM blob WHERE sha256 = %s",
                             (digest_of(env, "kitap", RUNBOOK),)).fetchone()[0])
    keep = {"MANIFEST.json": b"{}", "unrelated.txt": b"nothing erased in here"}
    shapes = [tar_of(keep) + b"x" * 512 + data,                    # after the end of the archive
              tar_of({**keep, "inner.tar": tar_of({"a.md": data})}),  # a tar inside a member: not the file itself
              tar_of({**keep, "stuffed.bin": b"head" + data + b"tail"}),  # inside a larger member
              tar_of(keep)]                                        # nothing erased: stays
    pids = [packages.receive(env, shape)["id"] for shape in shapes]
    erase(env, key, **scope_of(env))
    now = {r[0]: bytes(r[1]) for r in env.execute("SELECT id, package FROM package_import").fetchall()}
    assert [now[i] == b"" for i in pids] == [True, True, True, False]
    assert all(data not in v for v in now.values())


def test_a_short_erased_file_hidden_in_a_larger_member_of_a_failed_package_is_cleared_too(run_env, key, tmp_path):
    env = run_env
    src = tmp_path / "kurz"
    src.mkdir()
    (src / "kurz.md").write_text("Zq9")  # 3 bytes
    catalog.publish(env, book="kurz", title="kurz", files=read_source(licensed(src)), policy=LOCAL,
                    profile=profiles.spec("chunked"))
    authz.grant(env, "book:kurz", "curate", BY)
    keep = {"MANIFEST.json": b"{}", "unrelated.txt": b"nothing erased in here"}
    pids = [packages.receive(env, tar_of({**keep, "stuffed.bin": b"head" + b"Zq9" + b"tail"}))["id"],
            packages.receive(env, tar_of({**keep, "stuffed.bin": b"nothing that matches"}))["id"]]
    erase(env, key, files=[f"kurz/kurz.md@{content_id(env, 'kurz')}"])
    now = {r[0]: bytes(r[1]) for r in env.execute("SELECT id, package FROM package_import").fetchall()}
    assert [now[i] == b"" for i in pids] == [True, False]


# --- the second run needs the right too, and every name of a file in a package -------------------------------------

def test_the_same_plan_run_again_by_a_person_without_curate_is_refused(run_env, key):
    env = run_env
    scope = scope_of(env)
    plan = erasure.plan(env, by=BY, **scope)["plan_digest"]
    erase(env, key, plan=plan, **scope)
    before = tables_state(env)
    for by in ("user:andere", "user:ayse"):
        with pytest.raises(PermissionError) as refused:
            erase(env, key, plan=plan, by=by, **scope)
        assert "kitap" not in str(refused.value)
    assert tables_state(env) == before
    authz.grant(env, "book:kitap", "curate", "user:andere")
    assert not erase(env, key, plan=plan, by="user:andere", **scope)["changed"]  # a person who holds it may


def test_an_answer_named_on_its_own_is_idempotent_too(run_env, key, fake):
    aid = stored_answer(run_env, fake)
    plan = erasure.plan(run_env, by=BY, answers=[aid])["plan_digest"]
    first = erase(run_env, key, plan=plan, answers=[aid])
    again = erase(run_env, key, plan=plan, answers=[aid])
    assert first["changed"] and not again["changed"] and again["erasure"] == first["erasure"]


def test_a_failed_package_that_holds_the_file_under_any_member_name_is_cleared(run_env, key, tmp_path):
    env = run_env
    data = bytes(env.execute("SELECT data FROM blob WHERE sha256 = %s",
                             (digest_of(env, "kitap", RUNBOOK),)).fetchone()[0])
    keep = {"MANIFEST.json": b"{}", "unrelated.txt": b"nothing erased in here"}
    named = {"leak.txt": data, **keep}
    pids = []
    for members in (named, {"./content/x.md": data, **keep}, {"content/deep/er.md": data, **keep}, keep):
        pids.append(packages.receive(env, tar_of(members))["id"])
    erase(env, key, **scope_of(env))
    now = {r[0]: bytes(r[1]) for r in env.execute("SELECT id, package FROM package_import").fetchall()}
    assert [now[i] == b"" for i in pids] == [True, True, True, False]
    assert all(data not in v for v in now.values())


# --- the external copy: two writers, a short write, a failed write ---------------------------------------------------

def test_two_writers_of_a_new_external_copy_write_every_record_once(run_env, conn2, key, tmp_path):
    env = run_env
    erase(env, key, **scope_of(env, RUNBOOK))
    erase(env, key, **scope_of(env, POLICY_FILE))
    external = tmp_path / "e.jsonl"
    written, errors = [], []

    def go(conn):
        try:
            written.append(erasure.sync_external(conn, external))
        except Exception as exc:  # noqa: BLE001 (reported below)
            errors.append(exc)
    threads = [threading.Thread(target=go, args=(c,)) for c in (env, conn2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors and sorted(written) == [0, 2]
    assert erasure.verify(env, key.public_key(), erasure.external_records(external))["external"] == "ok"


def test_a_short_write_is_finished_and_a_failed_write_is_repaired_by_the_next_run(run_env, key, tmp_path, monkeypatch):
    env = run_env
    erase(env, key, **scope_of(env, RUNBOOK))
    erase(env, key, **scope_of(env, POLICY_FILE))
    external = tmp_path / "e.jsonl"
    real = os.write
    calls = []

    def short(fd, data):  # the disk takes ten bytes at a time
        calls.append(1)
        return real(fd, bytes(data)[:10])
    monkeypatch.setattr(os, "write", short)
    assert erasure.sync_external(env, external) == 2 and len(calls) > 2
    monkeypatch.setattr(os, "write", real)
    assert erasure.verify(env, key.public_key(), erasure.external_records(external))["external"] == "ok"
    external.unlink()

    def full(fd, data):  # two thirds of the data, then the disk is full
        real(fd, bytes(data)[:len(data) * 2 // 3])
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os, "write", full)
    with pytest.raises(OSError):
        erasure.sync_external(env, external)
    monkeypatch.setattr(os, "write", real)
    with pytest.raises(ValueError):  # a torn last line is not read as a copy
        erasure.external_records(external)
    assert erasure.sync_external(env, external) == 1  # the next run cuts the torn line and writes that record again
    assert len(external.read_text().splitlines()) == 2
    assert erasure.verify(env, key.public_key(), erasure.external_records(external))["external"] == "ok"
    external.write_bytes(external.read_bytes().rstrip(b"\n"))  # a whole last record that lacks its newline
    erase(env, key, **scope_of(env, "index.md"))
    assert erasure.sync_external(env, external) == 1 and len(external.read_text().splitlines()) == 3


def test_a_failed_sync_is_flushed_again_by_the_next_one_even_with_nothing_to_write(run_env, key, tmp_path, monkeypatch):
    env = run_env
    erase(env, key, **scope_of(env, RUNBOOK))
    external = tmp_path / "e.jsonl"
    real = os.fsync

    def broken(fd):
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(os, "fsync", broken)
    with pytest.raises(OSError):
        erasure.sync_external(env, external)  # the line is written, the flush failed
    calls = []
    monkeypatch.setattr(os, "fsync", lambda fd: (calls.append(fd), real(fd))[1])
    assert erasure.sync_external(env, external) == 0 and len(calls) == 2  # the file and its folder, again
    assert erasure.sync_external(env, external) == 0 and len(calls) == 4


def test_a_copy_that_is_not_the_start_of_the_chain_is_refused_and_not_changed(run_env, key, tmp_path):
    env = run_env
    erase(env, key, **scope_of(env, RUNBOOK))
    erase(env, key, **scope_of(env, POLICY_FILE))
    first, second = [r[0] for r in env.execute("SELECT id FROM erasure ORDER BY seq")]
    line = lambda rid: json.dumps(erasure.record_line(env, rid)) + "\n"  # noqa: E731
    for name, text in (("a gap", line(second)), ("a duplicate", line(first) + line(first)),
                       ("a foreign id", line(first) + json.dumps({"id": "er_" + "0" * 64}) + "\n"),
                       ("another order", line(second) + line(first))):
        external = tmp_path / f"{name.replace(' ', '-')}.jsonl"
        external.write_text(text)
        external.chmod(0o600)
        with pytest.raises(ValueError, match="start of the chain"):
            erasure.sync_external(env, external)
        assert external.read_text() == text, name


def test_a_copy_with_the_right_ids_and_a_changed_record_is_refused_and_not_changed(run_env, key, tmp_path):
    env = run_env
    erase(env, key, **scope_of(env, RUNBOOK))
    external = tmp_path / "e.jsonl"
    erasure.sync_external(env, external)
    erase(env, key, **scope_of(env, POLICY_FILE))
    record = json.loads(external.read_text().splitlines()[0])
    record["items"][0]["ref"] = "f" * 64
    text = json.dumps(record) + "\n"
    external.write_text(text)
    with pytest.raises(ValueError, match="as the database holds them"):
        erasure.sync_external(env, external)
    assert external.read_text() == text


def test_a_plan_digest_that_was_run_for_one_scope_is_not_accepted_for_another(run_env, key):
    env = run_env
    plan = erasure.plan(env, by=BY, **scope_of(env, RUNBOOK))["plan_digest"]
    erase(env, key, plan=plan, **scope_of(env, RUNBOOK))
    before = tables_state(env)
    with pytest.raises(ValueError, match="another scope"):
        erase(env, key, plan=plan, **scope_of(env, POLICY_FILE))
    assert tables_state(env) == before
    assert env.execute("SELECT count(*) FROM chunk WHERE path = %s AND erasure IS NULL", (POLICY_FILE,)).fetchone()[0] > 0
    assert not erase(env, key, plan=plan, **scope_of(env, RUNBOOK))["changed"]  # the same scope, in another order too


def sparse_tar(name: str, real_size: int) -> bytes:
    """A small archive whose one member claims `real_size` bytes (a sparse file): opening it would allocate that much."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as tar:
        info = tarfile.TarInfo("GNUSparseFile.0/" + name)
        block = b"0\n".ljust(512, b"\0")
        info.size = len(block)
        info.pax_headers = {"GNU.sparse.major": "1", "GNU.sparse.minor": "0", "GNU.sparse.name": name,
                            "GNU.sparse.realsize": str(real_size)}
        tar.addfile(info, io.BytesIO(block))
    return out.getvalue()


def test_a_failed_package_with_a_huge_claimed_member_is_cleared_without_opening_it(run_env, key, monkeypatch):
    env = run_env
    pid = packages.receive(env, sparse_tar("big.bin", 300 * 1024 * 1024))["id"]
    other = packages.receive(env, tar_of({"MANIFEST.json": b"{}", "unrelated.txt": b"small"}))["id"]
    reads = []
    real = tarfile.ExFileObject.read
    monkeypatch.setattr(tarfile.ExFileObject, "read", lambda self, *a: (reads.append(a), real(self, *a))[1])
    erase(env, key, **scope_of(env))
    assert not any(a == () or (a and a[0] is None) or (a and a[0] > 1 << 20) for a in reads)  # never read whole
    now = {r[0]: bytes(r[1]) for r in env.execute("SELECT id, package FROM package_import").fetchall()}
    assert now[pid] == b"" and now[other] != b""


def test_an_unrelated_file_is_not_taken_for_a_copy_and_not_changed(run_env, key, tmp_path):
    erase(run_env, key, **scope_of(run_env))
    chain_line = erasure.record_line(run_env, run_env.execute("SELECT id FROM erasure").fetchone()[0])
    cut = json.dumps(chain_line, sort_keys=True, separators=(",", ":"))[:40]
    for name, content in (("secrets", b"TOKEN=abc"), ("number", b"123"), ("text", b"hello\nworld"),
                          ("not a prefix", cut.replace("{", "[", 1).encode())):
        path = tmp_path / name.replace(" ", "-")
        path.write_bytes(content)
        path.chmod(0o600)
        with pytest.raises(ValueError):
            erasure.sync_external(run_env, path)
        assert path.read_bytes() == content, name
    path = tmp_path / "torn"  # a real start of the next record is repaired
    path.write_bytes(cut.encode())
    path.chmod(0o600)
    assert erasure.sync_external(run_env, path) == 1
    assert erasure.external_records(path) == [chain_line]


# --- the vacuum does not say ok while an older snapshot still holds the old bytes ------------------------------------

def test_the_vacuum_is_not_ok_while_a_session_from_before_the_erasure_holds_a_snapshot(run_env, conn2, key, capsys):
    env = run_env
    scope = scope_of(env)
    plan = erasure.plan(env, by=BY, **scope)["plan_digest"]
    conn2.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
    conn2.execute("SELECT 1")  # a snapshot older than the erasure; it touches no table, so the vacuum can run
    out = erase(env, key, plan=plan, **scope)
    assert out["changed"] and out["vacuum"].startswith("blocked") and "1 other session" in out["vacuum"]
    again = erase(env, key, plan=plan, **scope)  # still open: still not ok, and nothing else changes
    assert not again["changed"] and again["vacuum"].startswith("blocked")
    conn2.execute("COMMIT")
    assert erase(env, key, plan=plan, **scope)["vacuum"] == "ok"  # the same command again, after it ended


def test_the_command_exits_1_and_says_blocked_while_an_older_snapshot_is_open(run_env, conn2, owner_cli, key, monkeypatch,
                                                                              tmp_path, capsys):
    monkeypatch.setenv(signing.KEY_ENV, str(tmp_path / "k.pem"))
    scope = ["--file", f"kitap/{RUNBOOK}@{content_id(run_env)}"]
    plan = erasure.plan(run_env, by=BY, files=scope[1:])["plan_digest"]
    conn2.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
    conn2.execute("SELECT 1")
    assert cli.main(argv_of(plan, scope=scope)) == 1
    assert "vacuum: blocked" in capsys.readouterr().out
    conn2.execute("COMMIT")
    assert cli.main(argv_of(plan, scope=scope)) == 0
    assert "vacuum: ok" in capsys.readouterr().out


# --- the external file is opened once ---------------------------------------------------------------------------------

def test_a_link_a_folder_or_a_file_that_others_can_read_is_never_written_or_cut(run_env, key, tmp_path):
    env = run_env
    erase(env, key, **scope_of(env))
    victim = tmp_path / "victim.txt"
    victim.write_text("do not touch")
    victim.chmod(0o600)
    link = tmp_path / "link.jsonl"
    link.symlink_to(victim)
    with pytest.raises(OSError):  # a symbolic link is not followed
        erasure.sync_external(env, link)
    assert victim.read_text() == "do not touch"
    (tmp_path / "dir").mkdir()
    with pytest.raises(OSError):
        erasure.sync_external(env, tmp_path / "dir")
    open_file = tmp_path / "open.jsonl"
    open_file.write_text("")
    open_file.chmod(0o640)
    with pytest.raises(ValueError, match="no one else can read"):
        erasure.sync_external(env, open_file)
    assert open_file.read_text() == ""
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(ValueError, match="regular file"):
        erasure.sync_external(env, fifo)


def test_a_failed_package_with_a_broken_pax_header_is_cleared_and_the_erasure_goes_on(run_env, key):
    env = run_env
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as tar:
        info = tarfile.TarInfo("x.bin")
        info.size = 4
        info.pax_headers = {"GNU.sparse.map": "x,y", "GNU.sparse.size": "10", "GNU.sparse.major": "0",
                            "GNU.sparse.minor": "1"}  # a sparse map that is not numbers: the reader raises ValueError
        tar.addfile(info, io.BytesIO(b"abcd"))
    pid = env.execute("INSERT INTO package_import (status, package, reasons) VALUES ('rejected', %s, '[]') RETURNING id",
                      (out.getvalue(),)).fetchone()[0]  # `receive` itself raises on this archive (not part of this change)
    assert erase(env, key, **scope_of(env))["changed"]
    assert bytes(env.execute("SELECT package FROM package_import WHERE id = %s", (pid,)).fetchone()[0]) == b""


def test_the_hash_of_an_erased_package_in_the_record_is_the_hash_of_its_bytes(run_env, key, tmp_path):
    import hashlib
    env = run_env
    info = signing.generate(tmp_path / "pkg.key")
    private = signing.load_private(tmp_path / "pkg.key")
    packages.trust(env, open(info["public_key"], "rb").read(), expected_fingerprint=info["fingerprint"], name="A",
                   by="user:admin")
    package = packages.export(env, "kitap", private)
    pid = packages.receive(env, package)["id"]
    erase(env, key, **scope_of(env))
    (recorded,) = env.execute("SELECT sha256 FROM erasure_item WHERE kind = 'import' AND ref = %s", (str(pid),)).fetchone()
    assert bytes(recorded) == hashlib.sha256(package).digest()


@pytest.mark.parametrize("name, wrap", [
    ("gzip", lambda b: __import__("gzip").compress(b)), ("bzip2", lambda b: __import__("bz2").compress(b)),
    ("xz", lambda b: __import__("lzma").compress(b)), ("zlib", lambda b: __import__("zlib").compress(b)),
    ("zip", lambda b: _zip(b)), ("tar", lambda b: tar_of({"a.md": b}))])
def test_a_failed_package_with_the_file_inside_a_compressed_or_nested_archive_is_cleared(run_env, key, name, wrap):
    env = run_env
    data = bytes(env.execute("SELECT data FROM blob WHERE sha256 = %s",
                             (digest_of(env, "kitap", RUNBOOK),)).fetchone()[0])
    keep = {"MANIFEST.json": b"{}", "unrelated.txt": b"nothing erased in here"}
    pid = packages.receive(env, tar_of({**keep, f"inner.{name}": wrap(data)}))["id"]
    other = packages.receive(env, tar_of({**keep, "picture.bin": b"\x89PNG plain bytes"}))["id"]
    erase(env, key, **scope_of(env))
    now = {r[0]: bytes(r[1]) for r in env.execute("SELECT id, package FROM package_import").fetchall()}
    assert now[pid] == b"" and now[other] != b""


def _zip(data: bytes) -> bytes:
    import zipfile
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.md", data)
    return out.getvalue()


# --- a role that cannot see the other sessions cannot say ok ------------------------------------------------------------

def test_a_role_that_cannot_see_other_sessions_snapshots_does_not_get_vacuum_ok(run_env, key, monkeypatch):
    env = run_env
    env.execute("DROP ROLE IF EXISTS kut_blind_t")
    env.execute("CREATE ROLE kut_blind_t NOLOGIN")
    try:
        assert erasure._sees_sessions(env)  # the test role is a superuser
        env.execute("SET ROLE kut_blind_t")
        try:
            assert not erasure._sees_sessions(env)
        finally:
            env.execute("RESET ROLE")
        env.execute("GRANT pg_read_all_stats TO kut_blind_t")
        env.execute("SET ROLE kut_blind_t")
        try:
            assert erasure._sees_sessions(env)
        finally:
            env.execute("RESET ROLE")
    finally:
        env.execute("DROP ROLE kut_blind_t")
    monkeypatch.setattr(erasure, "_sees_sessions", lambda conn: False)
    scope = scope_of(env)
    plan = erasure.plan(env, by=BY, **scope)["plan_digest"]
    out = erase(env, key, plan=plan, **scope)
    assert out["changed"] and out["vacuum"].startswith("unverified") and "pg_read_all_stats" in out["vacuum"]
    monkeypatch.undo()
    assert erase(env, key, plan=plan, **scope)["vacuum"] == "ok"  # a role that sees the sessions: the same command again


def test_a_new_plan_after_a_blocked_vacuum_does_not_report_ok(run_env, conn2, key):
    env = run_env
    scope = scope_of(env)
    conn2.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
    conn2.execute("SELECT 1")
    first = erase(env, key, **scope)
    assert first["vacuum"].startswith("blocked")
    again = erase(env, key, **scope)  # a new plan of the same scope: nothing is new, so nothing is vacuumed or checked
    assert not again["changed"] and again["erasure"] is None and again["earlier"] == [first["erasure"]]
    assert again["vacuum"].startswith("not run") and not again["vacuum"].startswith("ok")
    conn2.execute("COMMIT")
    plan = env.execute("SELECT summary->>'plan' FROM erasure").fetchone()[0]
    assert erase(env, key, plan=plan, **scope)["vacuum"] == "ok"  # the command of the earlier erasure checks it again


def test_a_changed_type_in_a_copy_is_a_change(run_env, key, tmp_path):
    env = run_env
    erase(env, key, **scope_of(env))
    external = tmp_path / "e.jsonl"
    erasure.sync_external(env, external)
    record = json.loads(external.read_text())
    assert record["summary"]["blob"] == 1
    for field, value in (("blob", True), ("chunk", float(record["summary"]["chunk"]))):
        changed = {**record, "summary": {**record["summary"], field: value}}
        assert changed == record  # Python calls 1, 1.0 and True equal; the hash does not
        assert erasure.verify(env, key.public_key(), [changed])["problem"].startswith("content")
        external.write_text(json.dumps(changed) + "\n")
        with pytest.raises(ValueError, match="as the database holds them"):
            erasure.sync_external(env, external)


# --- the planner statistics hold values of the erased text (the tester's reproduction) --------------------------------

@pytest.fixture
def twice(db, tmp_path):
    """The same short file in two books, so that its text is a most common value; ANALYZEd; the app role exists."""
    src = tmp_path / "kisa"
    src.mkdir()
    (src / "kurz.md").write_text(f"{NEEDLE} sakininin kisisel verisi\n")
    for book in ("kisa-a", "kisa-b"):
        catalog.publish(db, book=book, title=book, files=read_source(licensed(src)), policy=POLICY,
                        profile=profiles.spec("chunked"))
        authz.grant(db, f"book:{book}", "curate", BY)
    db.execute("ANALYZE chunk")
    return db


def test_the_planner_statistics_do_not_keep_the_erased_text(twice, key):
    env = twice
    assert stats_seen_by_app(env) >= 1 and statistics_residue(env)  # the tester's finding: visible before the run
    out = erase(env, key, digests=[digest_of(env, "kisa-a", "kurz.md")])
    assert out["vacuum"] == "ok", out["vacuum"]
    assert stats_seen_by_app(env) == 0
    assert statistics_residue(env) == {}, statistics_residue(env)
    assert residue(env) == {}


def test_extended_statistics_of_a_changed_table_are_rebuilt_too(twice, key):
    env = twice
    env.execute("CREATE STATISTICS chunk_ext_t (mcv) ON book, path FROM chunk")
    env.execute("ANALYZE chunk")
    env.execute("UPDATE chunk SET text = text")  # no-op for content; the extended statistics exist and are analysed
    erase(env, key, digests=[digest_of(env, "kisa-a", "kurz.md")])
    assert statistics_residue(env) == {}
    assert env.execute("SELECT count(*) FROM pg_statistic_ext_data").fetchone()[0] >= 1  # still there, rebuilt


def test_a_role_that_cannot_rewrite_the_statistics_does_not_get_vacuum_ok(twice, key, monkeypatch):
    env = twice
    monkeypatch.setattr(erasure, "_statistics", lambda conn, tables: (False, None, 0))
    out = erase(env, key, digests=[digest_of(env, "kisa-a", "kurz.md")])
    assert out["changed"] and out["vacuum"].startswith("unverified") and "pg_statistic" in out["vacuum"]
    monkeypatch.undo()
    plan = env.execute("SELECT summary->>'plan' FROM erasure").fetchone()[0]
    again = erasure.run(env, key, by=BY, plan_digest=plan, basis="kvkk_m7", request_ref="TICKET-1",
                        digests=[digest_of(env, "kisa-a", "kurz.md")])
    assert again["vacuum"] == "ok" and statistics_residue(env) == {}


def test_the_statistics_step_is_refused_for_a_role_that_is_not_a_superuser(twice):
    env = twice
    env.execute("DROP ROLE IF EXISTS kut_plain_t")
    env.execute("CREATE ROLE kut_plain_t NOLOGIN")
    env.execute("GRANT ALL ON ALL TABLES IN SCHEMA public TO kut_plain_t")
    try:
        env.execute("SET ROLE kut_plain_t")
        try:
            assert erasure._statistics(env, []) == (False, None, 0)
        finally:
            env.execute("RESET ROLE")
    finally:
        env.execute("DROP OWNED BY kut_plain_t")
        env.execute("DROP ROLE kut_plain_t")


def test_the_statistics_of_a_table_that_the_erasure_empties_are_cleared_too(db, key, tmp_path):
    env = db
    src = tmp_path / "leer"
    src.mkdir()
    (src / "a.md").write_text(f"{NEEDLE} sakininin kisisel verisi bir\n")
    (src / "b.md").write_text(f"{NEEDLE} sakininin kisisel verisi iki\n")
    catalog.publish(env, book="leer", title="leer", files=read_source(licensed(src)), policy=POLICY,
                    profile=profiles.spec("chunked"))
    authz.grant(env, "book:leer", "curate", BY)
    env.execute("ANALYZE blob")
    assert statistics_residue(env)  # the histogram of blob.data holds the bytes (hex, as bytea shows them)
    out = erase(env, key, versions=[f"leer@{content_id(env, 'leer')}"])
    assert env.execute("SELECT count(*) FROM blob").fetchone()[0] == 0  # the table is empty: ANALYZE alone keeps its stats
    assert out["vacuum"] == "ok", out["vacuum"]
    assert statistics_residue(env) == {}, statistics_residue(env)


def test_a_snapshot_opened_between_the_erasure_and_the_statistics_blocks_the_ok(twice, conn2, key, monkeypatch):
    env = twice
    real = erasure._statistics

    def late(conn, tables):  # a session that starts after the erasure committed and before the statistics are rebuilt
        conn2.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        conn2.execute("SELECT 1")
        return real(conn, tables)
    monkeypatch.setattr(erasure, "_statistics", late)
    out = erase(env, key, digests=[digest_of(env, "kisa-a", "kurz.md")])
    assert out["changed"] and out["vacuum"].startswith("blocked"), out["vacuum"]
    conn2.execute("COMMIT")


def test_a_snapshot_that_ends_during_the_catalog_rewrite_still_blocks_the_ok(twice, conn2, key, monkeypatch):
    env = twice
    real, rewrite = erasure._statistics, erasure._rewrite_catalogs

    def early(conn, tables):  # a session whose snapshot is older than the statistics transaction
        conn2.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        conn2.execute("SELECT 1")
        return real(conn, tables)

    def ends(conn, extended):  # it ends while the catalogs are rewritten: the last check no longer sees it
        conn2.execute("COMMIT")
        rewrite(conn, extended)
    monkeypatch.setattr(erasure, "_statistics", early)
    monkeypatch.setattr(erasure, "_rewrite_catalogs", ends)
    out = erase(env, key, digests=[digest_of(env, "kisa-a", "kurz.md")])
    assert out["changed"] and out["vacuum"].startswith("blocked"), out["vacuum"]


@pytest.mark.parametrize("window_bits", [9, 10, 12, 15])
def test_a_zlib_stream_of_any_window_size_inside_a_failed_package_is_cleared(run_env, key, window_bits):
    import zlib
    env = run_env
    data = bytes(env.execute("SELECT data FROM blob WHERE sha256 = %s",
                             (digest_of(env, "kitap", RUNBOOK),)).fetchone()[0])
    packed = zlib.compressobj(wbits=window_bits)
    stream = packed.compress(data) + packed.flush()
    assert stream[0] & 0x0F == 8
    keep = {"MANIFEST.json": b"{}", "unrelated.txt": b"nothing erased in here"}
    pid = packages.receive(env, tar_of({**keep, "inner.z": stream}))["id"]
    erase(env, key, **scope_of(env))
    assert bytes(env.execute("SELECT package FROM package_import WHERE id = %s", (pid,)).fetchone()[0]) == b""


def test_a_member_of_an_unknown_type_that_carries_the_file_gzipped_clears_the_failed_package(run_env, key):
    import gzip
    env = run_env
    data = bytes(env.execute("SELECT data FROM blob WHERE sha256 = %s",
                             (digest_of(env, "kitap", RUNBOOK),)).fetchone()[0])
    packed = gzip.compress(data)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, kind, payload in (("MANIFEST.json", tarfile.REGTYPE, b"{}"), ("odd.bin", b"Z", packed)):
            info = tarfile.TarInfo(name)
            info.size, info.type = len(payload), kind
            tar.addfile(info, io.BytesIO(payload))
    pid = env.execute("INSERT INTO package_import (status, package, reasons) VALUES ('rejected', %s, '[]') RETURNING id",
                      (out.getvalue(),)).fetchone()[0]
    keep = packages.receive(env, tar_of({"MANIFEST.json": b"{}", "unrelated.txt": b"small"}))["id"]
    erase(env, key, **scope_of(env))
    now = {r[0]: bytes(r[1]) for r in env.execute("SELECT id, package FROM package_import").fetchall()}
    assert now[pid] == b"" and now[keep] != b""


def v7_tar(members: dict[str, bytes]) -> bytes:
    """A tar in the old V7 format: no `ustar` marker anywhere."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    raw = bytearray(out.getvalue())
    for at in range(0, len(raw) - 512, 512):
        if raw[at + 257:at + 265] and any(raw[at:at + 100]):  # a header block: blank magic and version, redo the checksum
            raw[at + 257:at + 265] = bytes(8)
            raw[at + 148:at + 156] = b" " * 8
            raw[at + 148:at + 156] = b"%06o\0 " % sum(raw[at:at + 512])
            break
    return bytes(raw)


def test_a_v7_tar_inside_a_member_of_a_failed_package_clears_it(run_env, key):
    import gzip
    env = run_env
    data = bytes(env.execute("SELECT data FROM blob WHERE sha256 = %s",
                             (digest_of(env, "kitap", RUNBOOK),)).fetchone()[0])
    inner = v7_tar({"a.gz": gzip.compress(data)})
    assert inner[257:262] != b"ustar" and data not in inner and not inner.startswith(b"\x1f\x8b")
    keep = {"MANIFEST.json": b"{}", "unrelated.txt": b"nothing erased in here"}
    pid = packages.receive(env, tar_of({**keep, "inner.bin": inner}))["id"]
    other = packages.receive(env, tar_of({**keep, "plain.bin": b"\x00" * 600 + b"not a header"}))["id"]
    erase(env, key, **scope_of(env))
    now = {r[0]: bytes(r[1]) for r in env.execute("SELECT id, package FROM package_import").fetchall()}
    assert now[pid] == b"" and now[other] != b""


def test_a_zip_with_a_prefix_inside_a_member_of_a_failed_package_clears_it(run_env, key):
    env = run_env
    data = bytes(env.execute("SELECT data FROM blob WHERE sha256 = %s",
                             (digest_of(env, "kitap", RUNBOOK),)).fetchone()[0])
    inner = b"#!/bin/sh\nexit 0\n" + _zip(data)  # a self-extracting form: valid zip, no signature at the start
    assert not inner.startswith(b"PK") and data not in inner
    keep = {"MANIFEST.json": b"{}", "unrelated.txt": b"nothing erased in here"}
    pid = packages.receive(env, tar_of({**keep, "inner.sfx": inner}))["id"]
    other = packages.receive(env, tar_of({**keep, "plain.bin": b"just some bytes"}))["id"]
    erase(env, key, **scope_of(env))
    now = {r[0]: bytes(r[1]) for r in env.execute("SELECT id, package FROM package_import").fetchall()}
    assert now[pid] == b"" and now[other] != b""
