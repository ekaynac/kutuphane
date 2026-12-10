"""D89 (#271, S2), N11 reader part: a redacted note shows `retired` and `erased`, never `pending`; it is not in the
curator queue; verify-acts counts its signed act as erased; a curator act on it is refused."""
import pytest

from kutuphane import curation, curatorqueue, notes, notesquery, passkey
from kutuphane.gate import Actor
from test_curatorweb import CFG, U, act, client, env, note, ready  # noqa: F401 (env and client are fixtures)
from test_erasure import key  # noqa: F401 (a fixture)
from test_erasure_readers import erase_notes

J = "hafiza"
def redact(conn, key, *refs):
    """The record and the redaction of notes, in one transaction. er_…"""
    _, er = erase_notes(conn, key, *[r.split("@")[1] for r in refs])
    conn.commit()
    return er


def seq_of(conn, ref):
    return conn.execute("SELECT seq FROM note WHERE id = %s", (ref.split("@")[1],)).fetchone()[0]


def shown(conn, ref):
    out = notesquery.query_notes(conn, Actor(U, channel="http"), for_model=False, book=J, refs=[ref],
                                 sets=("current", "open", "history"))
    (item,) = out["items"]
    return item


def test_a_redacted_note_is_retired_not_pending_and_has_no_text(env, key):
    pending, approved = note(env, "personal data in a pending note"), note(env, "personal data in an approved note")
    env.execute("INSERT INTO standing_event (note_seq, value, set_by, reason, correlation_id) "
                "VALUES (%s, 'approved', 'user:ayse', 'ok', 'c1')", (seq_of(env, approved),))
    seqs = [seq_of(env, pending), seq_of(env, approved)]
    assert [notes.effective_standing(env, [s], notes.NOW)[s][0] for s in seqs] == ["pending", "approved"]
    er = redact(env, key, pending, approved)
    for ref, seq in zip((pending, approved), seqs):
        assert notes.effective_standing(env, [seq], notes.NOW)[seq][0] == "retired"
        item = shown(env, ref)
        assert item["standing"] == "retired" and item["text"] is None and item["withheld"] == "erased"
        assert item["erased"] == er and item["current"] is False
    assert notes.effective_standing(env, seqs[:1], 1)[seqs[0]][0] == "retired"  # an older watermark does not bring it back
    # the second one keeps the event that approved it: the history stays, the standing is retired
    assert notes.effective_standing(env, [seqs[1]], notes.NOW)[seqs[1]][1] is not None


def test_a_redacted_note_is_not_in_the_curator_queue_and_takes_no_act(env, client, key):
    gone, kept = note(env, "personal data"), note(env, "an ordinary pending note")
    assert curatorqueue.queue(env, U)["pending"] == 2
    er = redact(env, key, gone)
    page = curatorqueue.queue(env, U)
    assert page["pending"] == 1 and [m["ref"] for g in page["groups"] for m in g["members"]] == [kept]
    with pytest.raises(curation.IntegrityRefused, match=rf"erased \({er}\)"):
        curation.check_integrity(env, seq_of(env, gone), gone.split("@")[1])
    assert er


def test_verify_acts_counts_the_signed_act_of_an_erased_note_as_erased_not_as_a_problem(env, client, key):
    ref, other = note(env, "personal data approved on the phone"), note(env, "an ordinary note approved on the phone")
    auth = ready(env, client)
    act(client, auth, [{"ref": ref, "to": "approved"}])
    act(client, auth, [{"ref": other, "to": "approved"}])
    assert passkey.verify_acts(env, CFG) == {"acts": 2, "problems": []}
    er = redact(env, key, ref)
    seq = seq_of(env, ref)
    assert notes.effective_standing(env, [seq], notes.NOW)[seq][0] == "retired"  # not `pending`: the id no longer fits
    assert passkey.verify_acts(env, CFG) == {"acts": 2, "problems": [], "erased": 1}
    assert shown(env, ref)["erased"] == er
    # a redacted note with a changed id is not a free pass: an ordinary note whose parts changed is still a problem
    env.execute("UPDATE note SET body = 'tampered' WHERE id = %s", (other.split("@")[1],))
    assert [p["problem"] for p in passkey.verify_acts(env, CFG)["problems"]] == ["contents"]


def test_a_curator_who_opens_a_redacted_note_by_its_ref_sees_no_text(env, client, key):
    ref = note(env, "personal data in a note a curator opens")
    er = redact(env, key, ref)
    item = curatorqueue.note(env, U, ref)["item"]
    assert item["text"] is None and item["withheld"] == "erased" and item["erased"] == er
    assert item["standing"] == "retired" and item["integrity"] is None


# --- S4: through `erase run` --------------------------------------------------------------------------------------

def test_a_run_retires_the_closure_in_the_queue_in_verify_acts_and_in_since(env, client, key, okf_dir):
    from datetime import datetime, timedelta, timezone

    from kutuphane import authz, catalog, erasure, profiles
    from kutuphane.source import read_source
    from conftest import licensed
    from test_curatorweb import A, LOCAL
    from test_erasure_readers import content_id
    from test_notes import handle

    catalog.publish(env, book="kitap", title="kitap", files=read_source(licensed(okf_dir)), policy=LOCAL,
                    profile=profiles.spec("chunked"))
    authz.grant(env, "book:kitap", "read", U)
    authz.grant(env, "book:kitap", "curate", U)
    authz.delegate(env, delegator=U, delegate_to=A, obj="book:kitap", mode="read",
                   expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
    p = handle(env, "kitap")
    root = note(env, "Personal data on the first page", links=[{"type": "derived_from", "ref": p}])
    child = note(env, "A note derived from the personal data", links=[{"type": "derived_from", "ref": root}])
    other = note(env, "An ordinary note about backups")
    auth = ready(env, client)
    act(client, auth, [{"ref": root, "to": "approved"}])
    act(client, auth, [{"ref": other, "to": "approved"}])
    assert passkey.verify_acts(env, CFG) == {"acts": 2, "problems": []}
    assert curatorqueue.queue(env, U)["pending"] == 1  # the child
    before = notesquery.watermark(env)
    scope = {"files": [f"kitap/{p.split('/', 2)[2].rsplit('#', 1)[0]}@{content_id(env)}"]}
    plan = erasure.plan(env, by=U, **scope)["plan_digest"]
    out = erasure.run(env, key, by=U, plan_digest=plan, basis="gdpr_17", request_ref="T-9", **scope)
    assert out["counts"]["note"] == 2
    seqs = [seq_of(env, r) for r in (root, child, other)]
    assert [notes.effective_standing(env, [s], notes.NOW)[s][0] for s in seqs] == ["retired", "retired", "approved"]
    # not in the queue, no act on it, its signed act is counted as erased and is no problem
    assert curatorqueue.queue(env, U)["pending"] == 0
    assert passkey.verify_acts(env, CFG) == {"acts": 2, "problems": [], "erased": 1}
    with pytest.raises(curation.IntegrityRefused, match="erased"):
        curation.check_integrity(env, seqs[0], root.split("@")[1])
    # since: both left, with the erasure; the approved note that stays does not
    page = notesquery.query_notes(env, Actor(U, channel="http"), for_model=False, book=J, since=before,
                                  sets=("current", "open"))
    assert sorted((x["ref"], x["standing"], x["erased"]) for x in page["left"]) == sorted(
        (r, "retired", out["erasure"]) for r in (root, child))
    # the signed reason of an act stays as it was signed (R5: editing it would break verify-acts)
    assert env.execute("SELECT count(*) FROM curator_challenge WHERE payload ->> 'reason' = 'checked'").fetchone()[0] >= 2
