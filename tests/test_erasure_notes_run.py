"""D89 (#271, S4): `erase run` for notes. N11 through the run (the `derived_from` closure is erased whole, a note that
only cites stays and shows `erased`, an erased note is `retired` and leaves through `since`), the journal and decision
exports, N6 for the note tables and `note_vector`, N12 for journals, N8 for the note records."""
import json

import pytest

from kutuphane import authz, decisions, erasure, gate, journalexport, noteimport, notes, notesquery
from kutuphane.gate import Actor
from test_erasure import CURATOR, digest_of, key, tables_state  # noqa: F401 (key is a fixture)
from test_erasure_readers import content_id, passage
from test_erasure_run import NEEDLE, dump_text, holds, residue, secret_book  # noqa: F401 (secret_book: a fixture)
from test_notes import J, U, allow, env, handle, journal, mcp, propose  # noqa: F401 (env is a fixture)

BY = CURATOR


@pytest.fixture
def s4(env):
    authz.grant(env, "book:kitap", "curate", BY)
    authz.grant(env, f"book:{J}", "curate", BY)
    return env


def path_of(passage_handle: str) -> str:
    return passage_handle.split("/", 2)[2].rsplit("#", 1)[0]


def scope_of(conn, passage_handle: str, book="kitap") -> dict:
    return {"files": [f"{book}/{path_of(passage_handle)}@{content_id(conn, book)}"]}


def erase(conn, key, *, by=BY, **scope):
    plan = erasure.plan(conn, by=by, **scope)["plan_digest"]
    return erasure.run(conn, key, by=by, plan_digest=plan, basis="kvkk_m7", request_ref="TICKET-4", **scope)


def derived(conn, text, source, book=J, **args):
    return propose(conn, mcp(), text=text, links=[{"type": "derived_from", "ref": source}], book=book, **args)["ref"]


def item_of(conn, ref, **kw):
    out = notesquery.query_notes(conn, Actor(U, channel="http"), for_model=False, book=J, refs=[ref],
                                 sets=("current", "open", "history"), **kw)
    (item,) = out["items"]
    return item


class Closure:
    """A passage, a note derived from it, a note derived from that note, a note that only cites it, an unrelated note."""

    def __init__(self, conn):
        self.passage = handle(conn, "kitap")
        self.root = derived(conn, "Zephyrine Quibblewick lives at Orchard Lane", self.passage)
        self.child = derived(conn, "Quibblewick moved to Harbour Street in spring", self.root)
        self.cites = propose(conn, mcp(), text="Orchard Lane is quiet at night", citations=[self.passage])["ref"]
        self.unrelated = propose(conn, mcp(), text="Backups run at three in the morning")["ref"]
        self.keeps = derived(conn, "A note derived from the unrelated note", self.unrelated)
        conn.commit()

    @property
    def erased(self):
        return [self.root, self.child]


# --- N11: the closure through the run ----------------------------------------------------------------------------

def test_a_run_erases_the_derived_closure_whole_and_keeps_the_note_that_only_cites(s4, key):
    env, c = s4, Closure(s4)
    ids = lambda *refs: sorted(r.split("@")[1] for r in refs)  # noqa: E731
    plan = erasure.plan(env, by=BY, **scope_of(env, c.passage))
    assert plan["notes"] == ids(*c.erased) and plan["counts"]["note"] == 2
    assert [r["ref"] for r in plan["review"]] == ids(c.cites)
    out = erase(env, key, **scope_of(env, c.passage))
    assert out["changed"] and out["counts"]["note"] == 2 and out["vacuum"] == "ok"
    marks = {r[0]: r[1:] for r in env.execute("SELECT book || '@' || id, body, tsv IS NULL, search, ai_input, "
                                              "erasure IS NOT NULL FROM note").fetchall()}
    for ref in c.erased:
        assert marks[ref] == ("[erased]", True, False, False, True)
    for ref in (c.cites, c.unrelated, c.keeps):
        assert marks[ref][0] != "[erased]" and marks[ref][4] is False
    assert env.execute("SELECT kind, ref, sha256 FROM erasure_item WHERE kind = 'note' ORDER BY ref").fetchall() == [
        ("note", i, None) for i in ids(*c.erased)]
    # the erased notes read as retired and erased, never as pending; their ids, links and Standing events stay
    for ref in c.erased:
        item = item_of(env, ref)
        assert item["standing"] == "retired" and item["text"] is None and item["withheld"] == "erased"
        assert item["erased"] == out["erasure"] and item["current"] is False
    # the note that only cites stays whole; its citation shows the erasure of the passage
    stays = item_of(env, c.cites)
    assert stays["text"] == "Orchard Lane is quiet at night" and stays["standing"] == "pending"
    assert [(x["ref"], x["erased"]) for x in stays["citations"]] == [(c.passage, out["erasure"])]
    assert "erased" not in item_of(env, c.unrelated)
    assert erasure.verify(env, key.public_key())["ok"]


def test_an_erased_note_leaves_through_since_and_nothing_else_does(s4, key):
    env, c = s4, Closure(s4)
    before = notesquery.watermark(env)
    out = erase(env, key, **scope_of(env, c.passage))
    page = notesquery.query_notes(env, Actor(U, channel="http"), for_model=False, book=J, since=before,
                                  sets=("current", "open"))
    assert sorted((x["ref"], x["standing"], x["erased"]) for x in page["left"]) == sorted(
        (ref, "retired", out["erasure"]) for ref in c.erased)
    assert all(x["seq"] is None or isinstance(x["seq"], int) for x in page["left"])
    assert sorted(i["ref"] for i in page["items"]) == []  # no item changed: nothing new, nothing else moved
    again = notesquery.query_notes(env, Actor(U, channel="http"), for_model=False, book=J,
                                   since=page["watermark"], sets=("current", "open"))
    assert again["left"] == [] and again["items"] == []


def test_a_note_named_on_its_own_pulls_its_derivatives_and_its_twin_in_another_journal(s4, key):
    env = s4
    journal(env, book="ekip")
    allow(env, "ekip", "read", "propose")
    authz.grant(env, "book:ekip", "curate", BY)
    text = "Zephyrine Quibblewick lives at Orchard Lane"
    here = propose(env, mcp(), text=text)["ref"]
    there = propose(env, mcp(), text=text, book="ekip")["ref"]
    child = derived(env, "Quibblewick moved to Harbour Street", here)
    assert here.split("@")[1] == there.split("@")[1]  # the id is the hash of the text: the same note in two journals
    plan = erasure.plan(env, by=BY, notes=[here])
    assert plan["counts"]["note"] == 3  # both copies and the derivative
    out = erase(env, key, notes=[here])
    assert out["counts"]["note"] == 3
    assert env.execute("SELECT count(*) FROM note WHERE erasure IS NOT NULL").fetchone()[0] == 3
    assert env.execute("SELECT count(*) FROM erasure_item WHERE kind = 'note'").fetchone()[0] == 2  # two ids
    assert child.split("@")[1] in plan["notes"]


def test_scope_unknown_lists_the_inputless_notes_that_stay_and_only_in_journals_of_the_caller(s4):
    env, c = s4, Closure(s4)
    journal(env, book="ekip")
    allow(env, "ekip", "read", "propose")
    propose(env, mcp(), text="A note of another journal", book="ekip")
    plan = erasure.plan(env, by=BY, **scope_of(env, c.passage))
    listed = sorted(f"{x['book']}@{x['ref']}" for x in plan["scope_unknown"])
    assert listed == sorted([c.cites, c.unrelated])  # no input recorded, origin not human; `ekip` is not looked at
    assert c.keeps not in listed and not set(c.erased) & set(listed)  # a recorded input is not unknown


# --- the exports ---------------------------------------------------------------------------------------------------

def test_the_journal_export_omits_the_erased_text_and_shows_the_erasure(s4, key):
    env, c = s4, Closure(s4)
    actor = Actor(U, channel="http")
    plain, _ = journalexport.export(env, actor, J)
    assert {r["id"]: r["text"] for r in plain}[c.root.split("@")[1]].startswith("Zephyrine")
    out = erase(env, key, **scope_of(env, c.passage))
    records, summary = journalexport.export(env, actor, J)
    by_id = {r["id"]: r for r in records}
    for ref in c.erased:
        r = by_id[ref.split("@")[1]]
        assert r["text"] is None and r["decision"] is None and r["withheld"] == "erased"
        assert r["erased"] == out["erasure"] and r["standing"] == "retired"
    for ref in (c.cites, c.unrelated):
        r = by_id[ref.split("@")[1]]
        assert r["text"] and "erased" not in r and r["withheld"] is None
    assert summary["withheld"] == 2 and "Quibblewick" not in json.dumps(records)
    # the record of an erased note is in the file, so a restore of this file cannot bring the text back
    lines = [json.dumps(r) for r in records if r["id"] == c.root.split("@")[1]]
    with pytest.raises(ValueError, match="withheld"):
        noteimport.run(env, Actor(U, channel="cli"), J, lines)


def test_the_decision_export_omits_the_erased_text_and_its_hash(s4, key):
    env = s4
    p = handle(env, "kitap")
    gone = derived(env, "Quibblewick asks which street", p, kind="decision_proposal",
                   decision={"options": ["Harbour Street", "Orchard Lane"], "choice": "Orchard Lane"})
    kept = propose(env, mcp(), text="Which backup hour", kind="decision_proposal",
                   decision={"options": ["three", "four"], "choice": "three"})["ref"]
    env.commit()
    actor = Actor(U, channel="http")
    before, _ = decisions.export(env, actor, [J])
    assert {r["ref"]: r for r in before}[gone]["context"]["text_sha256"]
    out = erase(env, key, **scope_of(env, p))
    records, summary = decisions.export(env, actor, [J])
    by_ref = {r["ref"]: r for r in records}
    r = by_ref[gone]
    assert r["withheld"] == "erased" and r["erased"] == out["erasure"] and r["standing"] == "retired"
    assert r["context"]["text"] is None and r["context"]["text_sha256"] is None
    assert r["options"] is None and r["choice"] is None and r["options_sha256"] is None and r["choice_sha256"] is None
    assert "erased" not in by_ref[kept] and by_ref[kept]["context"]["text_sha256"]
    assert "Quibblewick" not in json.dumps(records) and "Harbour" not in json.dumps(records)


# --- N6: no residue in the note tables --------------------------------------------------------------------------

def test_no_residue_in_any_note_table_or_in_note_vector_or_in_a_dump(secret_book, s4, key):
    env = s4
    allow(env, "gizli", "read")
    source = passage(env, "notlar.md", book="gizli")
    root = derived(env, f"{NEEDLE} sakininin kişisel notu ve adresi", source)
    child = derived(env, f"{NEEDLE} için ikinci not", root)
    env.commit()
    vector = "[" + ",".join(["0.25"] * 8) + "]"
    for ref in (root, child):
        env.execute("INSERT INTO note_vector (note_seq, model, embedding) SELECT seq, 'm', %s::vector FROM note "
                    "WHERE id = %s", (vector, ref.split("@")[1]))
    other = propose(env, mcp(), text="Backups run at three in the morning")["ref"]
    env.execute("INSERT INTO note_vector (note_seq, model, embedding) SELECT seq, 'm', %s::vector FROM note "
                "WHERE id = %s", (vector, other.split("@")[1]))
    before = residue(env)
    assert before.get("note.body") == 2 and holds(dump_text(env))  # the test sees the needle before the run
    out = erase(env, key, versions=[f"gizli@{content_id(env, 'gizli')}"])
    assert out["counts"]["note"] == 2 and out["counts"]["note_vector"] == 2 and out["vacuum"] == "ok"
    assert residue(env) == {}, residue(env)
    assert holds(dump_text(env)) == 0
    assert env.execute("SELECT count(*) FROM note_vector").fetchone()[0] == 1  # the vector of the other note stays
    assert env.execute("SELECT count(*) FROM note_vector v JOIN note n ON n.seq = v.note_seq "
                       "WHERE n.erasure IS NOT NULL").fetchone()[0] == 0


# --- N12: rights over journals ---------------------------------------------------------------------------------

def test_a_journal_without_curate_refuses_the_plan_and_the_run_and_is_not_named(s4, key):
    env, c = s4, Closure(s4)
    journal(env, book="ekip")
    allow(env, "ekip", "read", "propose")
    derived(env, "Quibblewick also appears in this journal", c.passage, book="ekip")
    env.commit()
    before = tables_state(env)
    scope = scope_of(env, c.passage)
    for call in (lambda: erasure.plan(env, by=BY, **scope),
                 lambda: erasure.run(env, key, by=BY, plan_digest="0" * 64, basis="kvkk_m7", request_ref="T-1", **scope)):
        with pytest.raises(PermissionError) as refused:
            call()
        assert "ekip" not in str(refused.value) and str(refused.value) == erasure.REFUSED
    assert tables_state(env) == before
    authz.grant(env, "book:ekip", "curate", BY)
    assert erasure.plan(env, by=BY, **scope)["counts"]["note"] == 3
    # an agent never orders an erasure, with or without curate
    with pytest.raises(ValueError, match="person"):
        erasure.plan(env, by="agent:kobra-7", **scope)


def test_a_note_on_its_own_needs_curate_on_its_journal(s4, key):
    env = s4
    ref = propose(env, mcp(), text="Quibblewick lives at Orchard Lane")["ref"]
    env.commit()
    env.execute("UPDATE grant_tuple SET revoked_at = now() WHERE object = %s AND relation = 'curate'", (f"book:{J}",))
    with pytest.raises(PermissionError) as refused:
        erasure.plan(env, by=BY, notes=[ref])
    assert J not in str(refused.value)


# --- N8: the record of a note holds no content -------------------------------------------------------------------

def test_the_record_and_the_external_copy_hold_no_substring_of_an_erased_note(s4, key, tmp_path):
    env, c = s4, Closure(s4)
    texts = [r[0] for r in env.execute("SELECT body FROM note WHERE erasure IS NULL AND id = ANY(%s)",
                                       ([r.split("@")[1] for r in c.erased],))]
    assert len(texts) == 2
    out = erase(env, key, **scope_of(env, c.passage))
    external = tmp_path / "erasures.jsonl"
    assert erasure.sync_external(env, external) == 1
    everything = json.dumps(env.execute("SELECT to_jsonb(e) FROM erasure e").fetchall(), default=str) + \
        json.dumps(env.execute("SELECT to_jsonb(i) FROM erasure_item i").fetchall(), default=str) + external.read_text()
    assert out["erasure"] in everything and "zephyrine" not in everything.lower()
    words = {w.strip(".,;:()[]{}\"'#").lower() for t in texts for w in t.split()}
    leaked = sorted(w for w in words if len(w) >= 5 and w in everything.lower())
    assert leaked == [], leaked


# --- nothing comes back ----------------------------------------------------------------------------------------

def test_the_text_of_an_erased_note_is_not_taken_in_again(s4, key):
    env, c = s4, Closure(s4)
    erase(env, key, notes=[c.unrelated])  # a note with no link: its id is the hash of its text alone
    count = env.execute("SELECT count(*) FROM note").fetchone()[0]
    vectors = env.execute("SELECT count(*) FROM note_vector").fetchone()[0]
    with pytest.raises(gate.Erased):
        notes.propose(env, mcp(), {"book": J, "kind": "finding", "text": "Backups run at three in the morning"})
    assert env.execute("SELECT count(*) FROM note").fetchone()[0] == count
    assert env.execute("SELECT count(*) FROM note_vector").fetchone()[0] == vectors


def test_the_same_plan_twice_changes_nothing_the_second_time(s4, key):
    env, c = s4, Closure(s4)
    scope = scope_of(env, c.passage)
    plan = erasure.plan(env, by=BY, **scope)["plan_digest"]
    first = erasure.run(env, key, by=BY, plan_digest=plan, basis="kvkk_m7", request_ref="T-1", **scope)
    after = tables_state(env)
    second = erasure.run(env, key, by=BY, plan_digest=plan, basis="kvkk_m7", request_ref="T-2", **scope)
    assert first["changed"] and not second["changed"] and second["erasure"] == first["erasure"]
    assert tables_state(env) == after
    # a person without curate on the journal of an erased note is not handed the record either
    env.execute("UPDATE grant_tuple SET revoked_at = now() WHERE object = %s AND relation = 'curate'", (f"book:{J}",))
    with pytest.raises(PermissionError):
        erasure.run(env, key, by=BY, plan_digest=plan, basis="kvkk_m7", request_ref="T-3", **scope)


# --- races ---------------------------------------------------------------------------------------------------------

def test_a_derived_note_that_is_being_written_makes_the_run_stop_and_a_new_plan_erases_it(s4, conn2, key):
    """A write that holds the memory lock when the run starts: the run waits for it, sees its note, and its old plan
    no longer fits. After a new plan, the closure erases the note: no derived note stays."""
    import threading
    import time
    env = s4
    passage_handle = handle(env, "kitap")
    scope = scope_of(env, passage_handle)
    plan = erasure.plan(env, by=BY, **scope)["plan_digest"]
    outcome = []

    def go():
        try:
            outcome.append(erasure.run(env, key, by=BY, plan_digest=plan, basis="kvkk_m7", request_ref="T-1", **scope))
        except Exception as exc:  # noqa: BLE001 (checked below)
            outcome.append(exc)
    conn2.execute("BEGIN")
    ref = derived(conn2, "Quibblewick is in a note that is still being written", passage_handle)
    thread = threading.Thread(target=go)
    thread.start()
    time.sleep(0.7)
    assert not outcome  # the run waits for the writer
    conn2.execute("COMMIT")
    thread.join(30)
    assert len(outcome) == 1 and isinstance(outcome[0], ValueError) and "plan changed" in str(outcome[0])
    assert env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 0
    out = erase(env, key, **scope)
    assert out["counts"]["note"] == 1
    assert env.execute("SELECT count(*) FROM note WHERE erasure IS NULL AND book || '@' || id = %s",
                       (ref,)).fetchone()[0] == 0


def test_a_propose_that_checked_its_passage_before_the_run_fails_at_its_commit(s4, conn2, key, monkeypatch):
    """The write read the passage while it existed; the run commits before the write takes the memory lock. The write
    must fail: a derived note of an erased passage is never stored after the run."""
    env = s4
    passage_handle = handle(env, "kitap")
    scope = scope_of(env, passage_handle)
    monkeypatch.setattr(erasure, "_vacuum", lambda *a: "ok")  # the open write would hold the vacuum
    real = notes._embed

    def erase_meanwhile(*args, **kw):
        monkeypatch.setattr(notes, "_embed", real)
        erase(conn2, key, **scope)
        return real(*args, **kw)
    monkeypatch.setattr(notes, "_embed", erase_meanwhile)
    with pytest.raises(gate.NotFound, match="no such passage"):
        derived(env, "Quibblewick is derived after the passage was checked", passage_handle)
    env.rollback()
    assert env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 1
    assert env.execute("SELECT count(*) FROM note WHERE erasure IS NULL AND body LIKE 'Quibblewick%%'"
                       ).fetchone()[0] == 0


def test_a_scope_unknown_change_between_plan_and_run_changes_the_digest_and_the_run_refuses(s4, key):
    env, c = s4, Closure(s4)
    scope = scope_of(env, c.passage)
    before = erasure.plan(env, by=BY, **scope)
    propose(env, mcp(), text="A new note with no recorded input")
    env.commit()
    after = erasure.plan(env, by=BY, **scope)
    assert len(after["scope_unknown"]) == len(before["scope_unknown"]) + 1
    assert after["plan_digest"] != before["plan_digest"]
    assert after["notes"] == before["notes"] and after["counts"] == before["counts"]  # only scope_unknown moved
    with pytest.raises(ValueError, match="plan changed"):
        erasure.run(env, key, by=BY, plan_digest=before["plan_digest"], basis="kvkk_m7", request_ref="T-1", **scope)
    assert env.execute("SELECT count(*) FROM erasure").fetchone()[0] == 0
    assert env.execute("SELECT count(*) FROM note WHERE erasure IS NOT NULL").fetchone()[0] == 0
