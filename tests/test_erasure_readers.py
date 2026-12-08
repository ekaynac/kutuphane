"""D89 (#271, S2): every reader recognises an erasure before anything can be erased (no `erase run` yet). The tests
mark rows the way `erase run` will (S3): as the owner role, the record first, then the cleared row and the missing
bytes. N1 search, N2 open_citation / read_document / list_files, N3 stored answers, N4 re-entry, N5 export, N13 AT-09."""
import os

import psycopg
import pytest

from conftest import TEST_DSN_ENV, licensed
from kutuphane import answers, audit, catalog, erasure, gate, jobs, noteimport, notes, outcomes, packages, profiles
from kutuphane import search, server, signing, vectors
from kutuphane.gate import Actor
from kutuphane.source import read_source
from test_answers import fake  # noqa: F401 (a fixture)
from test_erasure import add_record, digest_of, key  # noqa: F401 (key is a fixture)
from test_server import keys, verifier  # noqa: F401 (fixtures)
from test_notes import B, J, LOCAL, U, allow, env, mcp, propose, row  # noqa: F401 (env is a fixture)

QUESTION = "Erişim kayıtları ne kadar saklanır?"
POLICY_FILE = "politika/veri-saklama.md"
RUNBOOK = "runbook/yedek-geri-yukleme.md"


def dsn():
    return os.environ[TEST_DSN_ENV]


def record(conn, key, items):
    """The next record of the chain: (seq, er_…)."""
    last = conn.execute("SELECT hash, count(*) OVER () FROM erasure ORDER BY seq DESC LIMIT 1").fetchone()
    seq, _ = add_record(conn, bytes(last[0]) if last else erasure.GENESIS, key, (last[1] if last else 0) + 1, items)
    return seq, conn.execute("SELECT id FROM erasure WHERE seq = %s", (seq,)).fetchone()[0]


def add_vectors(conn, path, book="kitap"):
    """A dummy vector for every passage of `path`: the semantic ranking has something to find."""
    conn.execute("INSERT INTO chunk_vector (book, content_id, profile_id, path, ordinal, model, embedding, truncated, "
                 "input_sha256) SELECT book, content_id, profile_id, path, ordinal, 'm', %s::vector, false, 'h' "
                 "FROM chunk WHERE book = %s AND path = %s", ("[" + ",".join(["0.1"] * 1024) + "]", book, path))


def erase_file(conn, key, path, *, book="kitap", extra=(), keep_vectors=False):
    """What S3 does to a file, in ONE transaction (migration 056 refuses a record whose marks are not there at commit):
    the record, the cleared and marked passages, no vector, no bytes. (seq, er_…, digest)."""
    digest = digest_of(conn, book, path)
    with conn.transaction():
        seq, er = record(conn, key, [{"kind": "digest", "ref": digest, "sha256": None}, *extra])
        conn.execute("UPDATE chunk c SET erasure = %s, text = '', tsv = ''::tsvector FROM content_version v, "
                     "jsonb_array_elements(v.manifest) m WHERE v.book = c.book AND v.id = c.content_id "
                     "AND m.value->>'path' = c.path AND m.value->>'sha256' = %s", (seq, digest))
        if not keep_vectors:
            conn.execute("DELETE FROM chunk_vector v USING chunk c WHERE c.erasure = %s AND (v.book, v.content_id, "
                         "v.profile_id, v.path, v.ordinal) = (c.book, c.content_id, c.profile_id, c.path, c.ordinal)",
                         (seq,))
        conn.execute("DELETE FROM blob WHERE sha256 = %s", (digest,))
        for item in extra:  # an answer item: the answer is cleared in the same transaction
            conn.execute("UPDATE answer SET erasure = %s, body = NULL WHERE id = %s", (seq, item["ref"]))
    return seq, er, digest


REDACT = ("UPDATE note SET erasure = %s, body = '[erased]', tsv = NULL, search = false, ai_input = false, "
          "options = NULL, choice = NULL WHERE id = %s")


def erase_notes(conn, key, *note_ids):
    """The record of the notes and their redaction, in one transaction. (seq, er_…)."""
    with conn.transaction():
        seq, er = record(conn, key, [{"kind": "note", "ref": n, "sha256": None} for n in note_ids])
        for n in note_ids:
            conn.execute(REDACT, (seq, n))
    return seq, er


def record_only(conn, key, items):
    """A record whose marks are NOT there: the owner switches the commit check off, as only the owner can. It stands
    for a database from before the check, and shows that the readers that follow the record do not need the marks."""
    conn.execute("ALTER TABLE erasure_item DISABLE TRIGGER erasure_marks_complete")
    try:
        return record(conn, key, items)
    finally:
        conn.execute("ALTER TABLE erasure_item ENABLE TRIGGER erasure_marks_complete")


def passage(conn, path, book="kitap") -> str:
    r = conn.execute("SELECT book, content_id, profile_id, path, ordinal FROM chunk WHERE book = %s AND path = %s "
                     "ORDER BY ordinal LIMIT 1", (book, path)).fetchone()
    return f"{r[0]}@{r[1]}/{r[2]}/{r[3]}#{r[4]}"


def content_id(conn, book="kitap") -> str:
    return conn.execute("SELECT current_content FROM book WHERE slug = %s", (book,)).fetchone()[0]


def classified(exc):
    return server._classify(exc)


# --- N1: search ---------------------------------------------------------------------------------------------------

def test_search_never_returns_a_passage_of_an_erased_file_lexical_or_semantic(env, key):
    add_vectors(env, RUNBOOK)
    vector = search.QueryVector("m", [0.1] * 1024)
    before = search.search(env, Actor(U), "doğrulanmış yedeği", vector=vector)
    assert RUNBOOK in {h.citation.path for h in before}
    erase_file(env, key, RUNBOOK, keep_vectors=True)  # the vector stays: the mark alone keeps the passage out
    for query in ("doğrulanmış yedeği", "bakım kipine"):
        after = search.search(env, Actor(U), query, vector=vector)
        assert RUNBOOK not in {h.citation.path for h in after}
        assert RUNBOOK not in {h.citation.path for h in search.search(env, Actor(U), query)}
    assert POLICY_FILE in {h.citation.path for h in search.search(env, Actor(U), "erişim kayıtları", vector=vector)}


# --- N2: open_citation, read_document, list_files -----------------------------------------------------------------

def test_a_reader_is_told_erased_and_a_caller_without_the_right_gets_the_old_text(env, key):
    live, gone = passage(env, POLICY_FILE), passage(env, RUNBOOK)
    cid = content_id(env)
    _, er, _ = erase_file(env, key, RUNBOOK)
    with pytest.raises(gate.Erased) as caught:
        server.op_citation(dsn(), Actor(U), gone)
    assert classified(caught.value) == (404, f"not found: erased ({er})") and caught.value.erasure == er
    with pytest.raises(gate.Erased) as caught:
        server.op_file(dsn(), Actor(U), "kitap", cid, RUNBOOK)
    assert classified(caught.value) == (404, f"not found: erased ({er})")
    # no right on the book: the text of a passage or a file that was never erased, byte for byte
    for erased_call, live_call in ((lambda: server.op_citation(dsn(), Actor(B), gone),
                                    lambda: server.op_citation(dsn(), Actor(B), live)),
                                   (lambda: server.op_file(dsn(), Actor(B), "kitap", cid, RUNBOOK),
                                    lambda: server.op_file(dsn(), Actor(B), "kitap", cid, POLICY_FILE))):
        with pytest.raises(gate.Denied) as refused:
            erased_call()
        with pytest.raises(gate.Denied) as alive:
            live_call()
        assert classified(refused.value) == classified(alive.value) == (403, "forbidden")
    assert "erased" not in str(refused.value) and "er_" not in str(refused.value)
    # a passage that never existed keeps the fixed text; the refusal of the erased read is logged with its reason
    with pytest.raises(server.PassageNotFound):
        server.op_citation(dsn(), Actor(U), live.rsplit("#", 1)[0] + "#99")
    assert env.execute("SELECT count(*) FROM access_event WHERE reason = %s AND NOT allowed",
                       (f"not found: erased ({er})",)).fetchone()[0] >= 1


def test_list_files_keeps_the_entry_and_says_erased(env, key):
    erase_file(env, key, RUNBOOK)
    files = {f["path"]: f for f in server.op_book_files(dsn(), Actor(U), "kitap")["files"]}
    gone = files[RUNBOOK]
    assert gone["erased"] is True and gone["passages"] == 0 and gone["sha256"] and gone["size"] and gone["media_type"]
    assert all("erased" not in f for p, f in files.items() if p != RUNBOOK)  # the old bytes stay for every other file


# --- N3: stored answers -------------------------------------------------------------------------------------------

def stored_answer(conn, fake):
    fake.reply = "Erişim kayıtları iki yıl saklanır [1]."
    result = answers.ask(conn, fake.bridge(), Actor(U), QUESTION, model="qwen")
    assert result["status"] == "answered" and result["citations"][0]["path"] == POLICY_FILE
    return result["id"]


def test_a_reopened_answer_has_no_body_and_its_evidence_has_no_text(env, key, fake):
    aid = stored_answer(env, fake)
    assert answers.reopen(env, Actor(U), aid)["body"] and "erased" not in answers.reopen(env, Actor(U), aid)
    seq, er, _ = erase_file(env, key, POLICY_FILE, extra=[{"kind": "answer", "ref": aid, "sha256": None}])
    shown = answers.reopen(env, Actor(U), aid)
    assert shown["body"] is None and shown["status"] == "answered" and shown["question"] == QUESTION
    assert shown["erased"] == {"erasure": er, "at": env.execute("SELECT at FROM erasure WHERE seq = %s",
                                                                (seq,)).fetchone()[0].isoformat()}
    (evidence,) = shown["evidence"]
    assert evidence["text"] is None and evidence["erased"] is True and evidence["citation"]
    # a job result is the same reopened answer
    job, _ = jobs.submit(env, Actor(U), QUESTION, search.Scope())
    env.execute("UPDATE ask_job SET status = 'succeeded', answer_id = %s, finished_at = now() WHERE id = %s",
                (aid, job["job_id"]))
    assert jobs.result(env, Actor(U), job["job_id"]) == shown
    # nobody else sees more: the visibility rules of a stored answer stay
    with pytest.raises(gate.Denied):
        answers.reopen(env, Actor(B), aid)


def test_an_answer_whose_source_was_erased_never_shows_its_body_even_before_it_is_cleared(env, key, fake):
    aid = stored_answer(env, fake)
    erase_file(env, key, POLICY_FILE)  # the answer row itself is not marked yet
    shown = answers.reopen(env, Actor(U), aid)
    assert shown["body"] is None and shown["evidence"][0]["text"] is None and shown["erased"]["erasure"].startswith("er_")


# --- N4: re-entry -------------------------------------------------------------------------------------------------

def test_a_folder_with_an_erased_digest_is_not_ingested_again(env, key, okf_dir):
    files = read_source(licensed(okf_dir))
    _, er, digest = erase_file(env, key, RUNBOOK)
    with pytest.raises(ValueError, match=rf"{RUNBOOK}.*erased \({er}\)"):
        catalog.publish(env, book="neu", title="neu", files=files, policy=LOCAL, profile=profiles.spec("chunked"))
    assert env.execute("SELECT count(*) FROM blob WHERE sha256 = %s", (digest,)).fetchone()[0] == 0
    assert env.execute("SELECT count(*) FROM book WHERE slug = 'neu'").fetchone()[0] == 0


def test_a_package_that_lists_an_erased_digest_is_rejected_and_its_bytes_are_not_stored(env, key, tmp_path):
    info = signing.generate(tmp_path / "pkg.key")
    private = signing.load_private(tmp_path / "pkg.key")
    packages.trust(env, open(info["public_key"], "rb").read(), expected_fingerprint=info["fingerprint"], name="A",
                   by="user:admin")
    package = packages.export(env, "kitap", private)
    _, er, _ = erase_file(env, key, RUNBOOK)
    out = packages.receive(env, package)
    assert out["status"] == "rejected" and out["reasons"] == [f"file {RUNBOOK}: erased ({er}): its bytes are not accepted"]
    assert bytes(env.execute("SELECT package FROM package_import WHERE id = %s", (out["id"],)).fetchone()[0]) == b""


def test_an_erased_note_is_neither_written_nor_embedded_again(env, key, monkeypatch):
    text = "a note with personal data"
    ref = propose(env, mcp(), text=text)["ref"]
    note_id = ref.split("@")[1]
    seq, er = erase_notes(env, key, note_id)
    allow(env, J, "propose", user="user:w", agent="agent:w-1")  # may write, may not read the journal
    writes = lambda: (row(env, "SELECT count(*) FROM write_record")[0], row(env, "SELECT count(*) FROM note")[0],  # noqa: E731
                      row(env, "SELECT count(*) FROM note_vector")[0])
    before = writes()

    def no_embedding(*args, **kwargs):
        raise AssertionError("an erased note is never embedded again")
    monkeypatch.setattr(notes, "_embed", no_embedding)
    with pytest.raises(gate.Erased) as caught:  # a reader of the journal
        propose(env, mcp(), text=text)
    assert classified(caught.value) == (404, f"not found: erased ({er})")
    receipt = propose(env, mcp("agent:w-1", "user:w"), text=text)  # a writer only: today's receipt, no existence leak
    assert receipt["status"] == "recorded" and "candidates" not in receipt and "standing" not in receipt
    assert receipt["ref"] == ref and "erased" not in str(receipt)
    assert writes() == before


def test_an_old_jsonl_with_an_erased_note_is_refused(env, key):
    text = "record with personal data"
    ref = propose(env, mcp(), text=text)["ref"]
    seq, er = erase_notes(env, key, ref.split("@")[1])
    counted = lambda: row(env, "SELECT count(*) FROM note_import")[0]  # noqa: E731
    with pytest.raises(ValueError, match=rf"erased \({er}\)"):
        noteimport.run(env, Actor(U), J, ['{"id": "r1", "kind": "finding", "text": "%s"}' % text])
    assert counted() == 0


# --- N5: export ---------------------------------------------------------------------------------------------------

def test_export_refuses_a_current_version_with_an_erased_file_and_works_without_it(env, key, okf_dir, tmp_path):
    signing.generate(tmp_path / "x.key")
    private = signing.load_private(tmp_path / "x.key")
    assert packages.export(env, "kitap", private)
    _, er, _ = erase_file(env, key, RUNBOOK)
    with pytest.raises(packages.PackageError, match=rf"1 file\(s\) erased \({er}\): publish a version without them"):
        packages.export(env, "kitap", private)
    (okf_dir / RUNBOOK).unlink()
    catalog.publish(env, book="kitap", title="kitap", files=read_source(okf_dir), policy=LOCAL,
                    profile=profiles.spec("chunked"))
    assert packages.export(env, "kitap", private)


# --- N13: AT-09 ---------------------------------------------------------------------------------------------------

def test_explain_says_erased_for_a_call_of_an_erased_answer_and_missing_for_a_real_gap(env, key, fake):
    first, second = Actor(U), Actor(U)
    fake.reply = "Erişim kayıtları iki yıl saklanır [1]."
    aid = answers.ask(env, fake.bridge(), first, QUESTION, model="qwen")["id"]
    answers.ask(env, fake.bridge(), second, QUESTION, model="qwen")
    assert audit.explain(env, first.correlation_id, [])["model_calls"][0]["llmdap_status"] == "missing"
    seq, er, _ = erase_file(env, key, POLICY_FILE, extra=[{"kind": "answer", "ref": aid, "sha256": None}])
    report = audit.explain(env, first.correlation_id, [])
    assert [c["llmdap_status"] for c in report["model_calls"]] == ["erased"] and report["complete"]
    assert report["erased"] == [{"erasure": er, "kind": "answer", "ref": aid}]
    other = audit.explain(env, second.correlation_id, [])  # no erasure names this call: a real gap stays a gap
    assert [c["llmdap_status"] for c in other["model_calls"]] == ["missing"] and not other["complete"]
    assert other["erased"] == []
    by_answer = audit.explain_answer(env, aid, [])
    assert by_answer["complete"] and by_answer["erased"][0]["ref"] == aid


# --- the passes that read passage text: index, citation ---------------------------------------------------------------

def test_index_embeds_no_erased_passage_and_a_note_cannot_cite_one(env, key):
    from test_egress_audit import FakeBridge
    fake_bridge = FakeBridge()
    try:
        erase_file(env, key, RUNBOOK)
        live = env.execute("SELECT count(*) FROM chunk WHERE book = 'kitap' AND erasure IS NULL").fetchone()[0]
        assert vectors.index(env, fake_bridge.embedder(), "kitap").embedded == live
        assert all("" not in body["input"] for path, body in fake_bridge.requests if path.endswith("/embeddings"))
        assert env.execute("SELECT count(*) FROM chunk_vector v JOIN chunk c USING (book, content_id, profile_id, path, "
                           "ordinal) WHERE c.erasure IS NOT NULL").fetchone()[0] == 0
    finally:
        fake_bridge.server.shutdown()
    with pytest.raises(gate.NotFound, match="no such passage"):
        propose(env, mcp(), text="cites a gone passage", citations=[passage(env, RUNBOOK)])


def test_nothing_new_links_to_or_derives_from_an_erased_note_and_no_outcome_is_recorded_for_it(env, key):
    ref = propose(env, mcp(), text="personal data")["ref"]
    other = propose(env, mcp(), text="an ordinary note")["ref"]
    seq, _ = erase_notes(env, key, ref.split("@")[1])
    with pytest.raises(gate.NotFound, match="no such note"):
        notes.link(env, mcp(), other, "same_as", ref)
    with pytest.raises(gate.NotFound, match="no such note"):
        propose(env, mcp(), text="derived", links=[{"type": "derived_from", "ref": ref}])
    with pytest.raises(gate.NotFound, match="no such note"):
        outcomes.record(env, mcp(), {"ref": ref, "task_ref": "task-1", "result": "passed",
                                      "idempotency_key": "outcome-key-1"})


def test_a_package_that_fails_elsewhere_but_holds_erased_bytes_is_not_kept(env, key, tmp_path):
    info = signing.generate(tmp_path / "bad.key")
    private = signing.load_private(tmp_path / "bad.key")  # no trust: the receipt is refused before the files
    package = packages.export(env, "kitap", private)
    erase_file(env, key, RUNBOOK)
    out = packages.receive(env, package)
    assert out["status"] == "rejected" and out["reasons"] == ["signed by an unknown key"] and info
    assert bytes(env.execute("SELECT package FROM package_import WHERE id = %s", (out["id"],)).fetchone()[0]) == b""


def test_a_retry_of_an_outcome_written_before_the_erasure_is_not_found(env, key):
    ref = propose(env, mcp(), text="personal data")["ref"]
    args = {"ref": ref, "task_ref": "task-1", "result": "passed", "idempotency_key": "outcome-key-2"}
    assert outcomes.record(env, mcp(), args)[1] is False
    seq, _ = erase_notes(env, key, ref.split("@")[1])
    with pytest.raises(gate.NotFound, match="no such note"):
        outcomes.record(env, mcp(), args)


def test_an_unreadable_package_is_not_kept_once_a_digest_is_erased(env, key):
    erase_file(env, key, RUNBOOK)
    out = packages.receive(env, b"not a tar at all")
    assert out["status"] == "rejected"
    assert bytes(env.execute("SELECT package FROM package_import WHERE id = %s", (out["id"],)).fetchone()[0]) == b""


def test_the_record_decides_even_when_the_bytes_are_still_there(env, key):
    """A restored backup or a half-done erasure may leave the blob: no reader hands it out."""
    cid = content_id(env)
    digest = digest_of(env, "kitap", RUNBOOK)
    record_only(env, key, [{"kind": "digest", "ref": digest, "sha256": None}])
    assert env.execute("SELECT count(*) FROM blob WHERE sha256 = %s", (digest,)).fetchone()[0] == 1
    with pytest.raises(gate.Erased):
        server.op_file(dsn(), Actor(U), "kitap", cid, RUNBOOK)
    with pytest.raises(gate.Denied):  # no right: the old refusal
        server.op_file(dsn(), Actor(B), "kitap", cid, RUNBOOK)


def test_list_files_says_zero_passages_for_a_digest_that_only_the_record_names(env, key):
    record_only(env, key, [{"kind": "digest", "ref": digest_of(env, "kitap", RUNBOOK), "sha256": None}])
    files = {f["path"]: f for f in server.op_book_files(dsn(), Actor(U), "kitap")["files"]}
    assert files[RUNBOOK]["erased"] is True and files[RUNBOOK]["passages"] == 0 and files[POLICY_FILE]["passages"] > 0


def test_a_citation_of_a_file_that_only_the_record_names_is_erased_for_a_reader(env, key):
    gone = passage(env, RUNBOOK)
    _, er = record_only(env, key, [{"kind": "digest", "ref": digest_of(env, "kitap", RUNBOOK), "sha256": None}])
    with pytest.raises(gate.Erased) as caught:
        server.op_citation(dsn(), Actor(U), gone)
    assert caught.value.erasure == er
    with pytest.raises(gate.Denied):
        server.op_citation(dsn(), Actor(B), gone)


def test_the_receipt_of_an_erased_note_has_the_keys_of_a_normal_one_even_when_a_human_origin_is_asked(env, key):
    allow(env, J, "propose", user="user:w", agent="agent:w-1")
    writer = lambda: mcp("agent:w-1", "user:w")  # noqa: E731
    normal = propose(env, writer(), text="an ordinary note", origin="human")
    ref = propose(env, mcp(), text="personal data again")["ref"]
    seq, _ = erase_notes(env, key, ref.split("@")[1])
    erased = propose(env, writer(), text="personal data again", origin="human")
    assert "confirmation" in normal and set(erased) == set(normal) and set(erased["confirmation"]) == set(normal["confirmation"])


def test_reopen_hides_a_source_that_only_the_record_names(env, key, fake):
    aid = stored_answer(env, fake)
    record_only(env, key, [{"kind": "digest", "ref": digest_of(env, "kitap", POLICY_FILE), "sha256": None}])
    shown = answers.reopen(env, Actor(U), aid)  # no row is marked: the record decides
    assert shown["body"] is None and shown["evidence"][0]["text"] is None and shown["evidence"][0]["erased"] is True
    assert shown["erased"]["erasure"].startswith("er_")


def test_a_retry_with_a_key_gets_the_receipt_it_had_before_the_erasure(env, key):
    allow(env, J, "propose", user="user:w", agent="agent:w-1")
    writer = lambda: mcp("agent:w-1", "user:w")  # noqa: E731
    args = {"text": "personal data with a key", "origin": "human", "idempotency_key": "propose-key-1"}
    first = propose(env, writer(), **args)
    ref = first["ref"]
    seq, _ = erase_notes(env, key, ref.split("@")[1])
    assert propose(env, writer(), **args) == first


# --- migration 056: the record and its marks are committed together ----------------------------------------------------

def test_a_record_that_names_a_digest_cannot_commit_without_the_marks_of_its_chunks(env, key):
    digest = digest_of(env, "kitap", RUNBOOK)
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="not marked"):
        with env.transaction():
            record(env, key, [{"kind": "digest", "ref": digest, "sha256": None}])
    assert env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 0  # nothing of it is left
    # a partial mark is no mark: one chunk of the file left unmarked
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="not marked"):
        with env.transaction():
            seq, _ = record(env, key, [{"kind": "digest", "ref": digest, "sha256": None}])
            env.execute("UPDATE chunk SET erasure = %s, text = '', tsv = ''::tsvector WHERE path = %s AND ordinal = 0",
                        (seq, RUNBOOK))
            if env.execute("SELECT count(*) FROM chunk WHERE path = %s", (RUNBOOK,)).fetchone()[0] < 2:
                env.execute("INSERT INTO chunk (book, content_id, profile_id, path, ordinal, start_char, end_char, "
                            "text, instruction, tsv) SELECT book, content_id, profile_id, path, 99, 0, 1, 'x', false, "
                            "'x'::tsvector FROM chunk WHERE path = %s LIMIT 1", (RUNBOOK,))
    assert env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 0


def test_the_same_record_with_all_its_marks_commits_and_search_and_index_never_see_the_text(env, key):
    from kutuphane import vectors
    from test_egress_audit import FakeBridge
    erase_file(env, key, RUNBOOK)  # record, marks, no vector, no bytes: one transaction
    assert env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 1
    assert not env.execute("SELECT 1 FROM chunk WHERE path = %s AND erasure IS NULL", (RUNBOOK,)).fetchone()
    assert RUNBOOK not in {h.citation.path for h in search.search(env, Actor(U), "doğrulanmış yedeği")}
    bridge = FakeBridge()
    try:
        vectors.index(env, bridge.embedder(), "kitap")
        sent = [text for path, body in bridge.requests if path.endswith("/embeddings") for text in body["input"]]
        assert sent and not any("doğrulanmış" in text for text in sent)
    finally:
        bridge.server.shutdown()


def test_a_note_an_answer_and_an_import_record_needs_its_marks_too(env, key, fake):
    ref = propose(env, mcp(), text="personal data")["ref"]
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="not marked"):
        with env.transaction():
            record(env, key, [{"kind": "note", "ref": ref.split("@")[1], "sha256": None}])
    aid = stored_answer(env, fake)
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="not marked"):
        with env.transaction():
            record(env, key, [{"kind": "answer", "ref": aid, "sha256": None}])
    assert env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 0
    erase_notes(env, key, ref.split("@")[1])  # with the mark in the same transaction it commits
    assert env.execute("SELECT count(*) FROM erasure_item").fetchone()[0] == 1
    # an id that is not in this database has nothing to mark (a record that comes from another installation)
    with env.transaction():
        record(env, key, [{"kind": "note", "ref": "nt_" + "0" * 64, "sha256": None}])


# --- the readers that had no direct test: skill://, quotes, passage mapping, real HTTP -------------------------------

def test_a_skill_file_that_was_erased_is_not_found_erased_for_a_reader_and_forbidden_for_others(conn, tmp_path):
    from kutuphane import authz, skills
    folder = tmp_path / "skill"
    (folder / "demo").mkdir(parents=True)
    (folder / "demo" / "SKILL.md").write_text("---\nname: demo\ndescription: a demo skill\n---\n\nSteps.\n")
    (folder / "demo" / "notes.md").write_text("A note of the skill.\n")
    catalog.publish(conn, book="skills", title="skills", files=read_source(licensed(folder)), policy=LOCAL,
                    profile=profiles.spec("chunked"))
    authz.grant(conn, "book:skills", "read", U)
    authz.grant(conn, "book:skills", "activate", U)
    assert skills.read(conn, Actor(U), "skill://skills/demo/notes.md")[0]  # readable before
    key_path = tmp_path / "k.pem"
    signing.generate(key_path)
    digest = digest_of(conn, "skills", "demo/notes.md")
    with conn.transaction():
        seq, er = record(conn, signing.load_private(key_path), [{"kind": "digest", "ref": digest, "sha256": None}])
        conn.execute("UPDATE chunk c SET erasure = %s, text = '', tsv = ''::tsvector FROM content_version v, "
                     "jsonb_array_elements(v.manifest) m WHERE v.book = c.book AND v.id = c.content_id "
                     "AND m.value->>'path' = c.path AND m.value->>'sha256' = %s", (seq, digest))
        conn.execute("DELETE FROM blob WHERE sha256 = %s", (digest,))
    with pytest.raises(gate.Erased) as caught:
        skills.read(conn, Actor(U), "skill://skills/demo/notes.md")
    assert caught.value.erasure == er
    with pytest.raises(gate.Denied):
        skills.read(conn, Actor(B), "skill://skills/demo/notes.md")


def test_quotes_and_passage_mapping_skip_an_erased_passage(env, key, tmp_path):
    from kutuphane import authz, passagemap, quotes
    value = "Kayıtlar yedi yıl saklanır ve sonra silinir, istisna yoktur."
    folder = tmp_path / "q"
    folder.mkdir()
    (folder / "records.jsonl").write_text('{"rule": "%s"}\n' % value)
    (folder / "copy.md").write_text(value + "\n")
    catalog.publish(env, book="q", title="q", files=read_source(licensed(folder)), policy=LOCAL,
                    profile=profiles.spec("chunked"))
    authz.grant(env, "book:q", "read", U)
    copy = [h for h in search.search(env, Actor(U), "yedi yıl saklanır") if h.citation.path == "copy.md"]
    assert copy and quotes.quoted(env, Actor(U), copy, log=False)[1]  # the record is named before the erasure
    erase_file(env, key, "records.jsonl", book="q")  # the record values stay: only the mark keeps the passage out
    assert env.execute("SELECT count(*) FROM record_value WHERE path = 'records.jsonl'").fetchone()[0] > 0
    assert quotes.quoted(env, Actor(U), copy, log=False)[1] == {}
    # passage mapping: an erased passage has no text to map from, and no erased passage is a candidate
    row = env.execute("SELECT book, content_id, profile_id, path, ordinal FROM chunk WHERE path = %s LIMIT 1",
                      (RUNBOOK,)).fetchone()
    live = env.execute("SELECT book, content_id, profile_id, path, ordinal FROM chunk WHERE path = %s LIMIT 1",
                       (POLICY_FILE,)).fetchone()
    erase_file(env, key, RUNBOOK)
    mapped = passagemap._compute(env, [tuple(row), tuple(live)], {"kitap": (row[1], row[2])})
    assert mapped[tuple(row)] == (None, "none") and mapped[tuple(live)][0] is not None


def test_http_reads_of_an_erased_file_are_404_with_the_text_for_a_reader_and_403_for_others(env, key, keys, verifier):
    from starlette.testclient import TestClient
    from test_server import PUBLIC, bearer
    erase_file(env, key, RUNBOOK)
    app = server.create_app(dsn=dsn(), verifier=verifier, bridge=None, model=None, public_url=PUBLIC)
    path = f"/v1/files/kitap/{content_id(env)}/{RUNBOOK}"
    gone = passage(env, RUNBOOK)
    with TestClient(app) as client:
        got = client.get(path, headers=bearer(keys, sub="ayse"))
        assert got.status_code == 404 and got.json()["error"].startswith("not found: erased (er_")
        cited = client.get("/v1/citation", params={"handle": gone}, headers=bearer(keys, sub="ayse"))
        assert cited.status_code == 404 and cited.json() == got.json()
        for url, params in ((path, None), ("/v1/citation", {"handle": gone})):
            other = client.get(url, params=params, headers=bearer(keys, sub="mehmet"))
            assert other.status_code == 403 and other.json() == {"error": "forbidden"}


# --- a write that raced the erasure ------------------------------------------------------------------------------

def test_an_ingest_that_passed_its_check_before_the_erasure_committed_fails_at_its_own_commit(env, conn2, key, okf_dir,
                                                                                            monkeypatch):
    files = read_source(licensed(okf_dir))
    digest = digest_of(env, "kitap", RUNBOOK)
    monkeypatch.setattr(erasure, "of_digests", lambda *a: {})  # the check ran before the record was committed
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="not stored again"):
        with env.transaction():
            catalog.publish(env, book="neu", title="neu", files=files, policy=LOCAL, profile=profiles.spec("chunked"))
            erase_file(conn2, key, RUNBOOK)  # the other session commits the record and the marks
    assert env.execute("SELECT count(*) FROM book WHERE slug = 'neu'").fetchone()[0] == 0
    assert env.execute("SELECT count(*) FROM chunk WHERE book = 'neu'").fetchone()[0] == 0
    assert env.execute("SELECT count(*) FROM blob WHERE sha256 = %s", (digest,)).fetchone()[0] == 0
    assert RUNBOOK not in {h.citation.path for h in search.search(env, Actor(U), "doğrulanmış yedeği")}


def test_a_note_written_while_its_text_is_erased_fails_at_its_own_commit_and_a_late_erasure_fails_too(env, conn2, key,
                                                                                                   monkeypatch):
    monkeypatch.setattr(erasure, "of_notes", lambda *a: {})
    monkeypatch.setattr(notes, "_embed", lambda *a, **k: (None, "skipped:erased"))
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="not stored again"):
        with env.transaction():
            ref = propose(env, mcp(), text="text that is erased meanwhile")["ref"]
            with conn2.transaction():  # the record of that note id, committed by the other session
                record(conn2, key, [{"kind": "note", "ref": ref.split("@")[1], "sha256": None}])
    assert env.execute("SELECT count(*) FROM note").fetchone()[0] == 0
    # the other order: the erasure commits second and finds an unmarked row that it covers: it fails and can be run again
    ref = propose(env, mcp(), text="a note that stays")["ref"]
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="not marked"):
        with conn2.transaction():
            record(conn2, key, [{"kind": "note", "ref": ref.split("@")[1], "sha256": None}])


# --- the commit checks and receive are serialised by one lock -------------------------------------------------------

def blocked_while_locked(conn2, work) -> bool:
    """True when `work()` waits for the erasure lock that `conn2` holds, and finishes once it is released."""
    import threading
    import time
    done = threading.Event()
    errors = []

    def run():
        try:
            work()
        except Exception as exc:  # noqa: BLE001 (reported to the test)
            errors.append(exc)
        done.set()
    conn2.execute("BEGIN")
    erasure.lock(conn2)
    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.7)
    waited = not done.is_set()
    conn2.execute("COMMIT")
    thread.join(10)
    assert done.is_set() and not errors, errors
    return waited


def test_the_commit_check_of_a_write_waits_for_the_erasure_lock(env, conn2, okf_dir):
    files = read_source(licensed(okf_dir))
    def publish():
        catalog.publish(env, book="neu", title="neu", files=files, policy=LOCAL, profile=profiles.spec("chunked"))
    assert blocked_while_locked(conn2, publish)  # the check at COMMIT queues behind the lock holder
    assert env.execute("SELECT count(*) FROM book WHERE slug = 'neu'").fetchone()[0] == 1


def test_receive_holds_the_erasure_lock_from_its_check_to_its_write(env, conn2, tmp_path):
    info = signing.generate(tmp_path / "r.key")
    private = signing.load_private(tmp_path / "r.key")
    package = packages.export(env, "kitap", private)
    assert info
    assert blocked_while_locked(conn2, lambda: packages.receive(env, package))
    assert env.execute("SELECT count(*) FROM package_import").fetchone()[0] == 1
