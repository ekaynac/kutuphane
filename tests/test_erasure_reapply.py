"""D89 (#271, S5): `erase reapply` after a restore from a dump that is older than some erasures (N7), and what it refuses."""
import json
from datetime import datetime

import psycopg
import pytest

from kutuphane import authz, cli, erasure, packages, signing
from kutuphane import db as dbmod
from test_erasure import CURATOR, key, new_key, owner_cli, tables_state  # noqa: F401 (key, owner_cli: fixtures)
from test_erasure_notes_run import derived, s4  # noqa: F401 (s4: a fixture)
from test_erasure_readers import RUNBOOK, content_id, passage
from test_erasure_run import NEEDLE, _tampered, dump_text, holds, residue, scope_of, secret_book  # noqa: F401
from test_erasure_run import erase as erase_files
from test_notes import allow, env  # noqa: F401 (env: a fixture)

BY = CURATOR


# --- a dump and a restore ------------------------------------------------------------------------------------------

def dump(conn) -> dict:
    """The data of every table (binary COPY, the columns that are not generated) and the sequences: what a dump keeps."""
    tables = {}
    for (table,) in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1").fetchall():
        cols = ", ".join(f'"{c}"' for (c,) in conn.execute(
            "SELECT attname FROM pg_attribute WHERE attrelid = format('public.%%I', %s::text)::regclass AND attnum > 0 "
            "AND NOT attisdropped AND attgenerated = '' ORDER BY attnum", (table,)))
        with conn.cursor().copy(f'COPY "{table}" ({cols}) TO STDOUT (FORMAT binary)') as copy:
            tables[table] = (cols, b"".join(bytes(chunk) for chunk in copy))
    sequences = conn.execute("SELECT schemaname || '.' || sequencename, last_value FROM pg_sequences "
                             "WHERE schemaname = 'public'").fetchall()
    return {"tables": tables, "sequences": sequences}


def restore(conn, snap: dict) -> None:
    """A fresh schema, the migrations (the new software), then the data of the dump: the database of a restore."""
    conn.execute("DROP SCHEMA public CASCADE")
    conn.execute("CREATE SCHEMA public")
    dbmod.migrate(conn)
    conn.execute("SET session_replication_role = replica")  # a restore loads rows as they were: no triggers, no checks
    try:
        conn.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in snap["tables"]))
        for table, (cols, data) in snap["tables"].items():
            with conn.cursor().copy(f'COPY "{table}" ({cols}) FROM STDIN (FORMAT binary)') as copy:
                copy.write(data)
        for name, last in snap["sequences"]:
            if last is not None:
                conn.execute("SELECT setval(%s, %s)", (name, last))
    finally:
        conn.execute("SET session_replication_role = origin")


def lines(conn) -> list[dict]:
    return [erasure.record_line(conn, rid) for (rid,) in conn.execute("SELECT id FROM erasure ORDER BY seq")]


def write_copy(path, records: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in records))
    path.chmod(0o600)


def reapply(conn, key, path):
    return erasure.reapply(conn, key, erasure.external_records(path))


@pytest.fixture
def world(secret_book, s4, key, tmp_path):
    """The needle book, two notes derived from it (with vectors), a received package and a failed one, an external copy;
    `before` is a dump taken before any erasure."""
    env = s4
    allow(env, "gizli", "read")
    source = passage(env, "notlar.md", book="gizli")
    root = derived(env, f"{NEEDLE} sakininin kişisel notu ve adresi", source)
    child = derived(env, f"{NEEDLE} için ikinci not", root)
    vector = "[" + ",".join(["0.25"] * 8) + "]"
    for ref in (root, child):
        env.execute("INSERT INTO note_vector (note_seq, model, embedding) SELECT seq, 'm', %s::vector FROM note "
                    "WHERE id = %s", (vector, ref.split("@")[1]))
    info = signing.generate(tmp_path / "pkg.key")
    private = signing.load_private(tmp_path / "pkg.key")
    packages.trust(env, open(info["public_key"], "rb").read(), expected_fingerprint=info["fingerprint"], name="A",
                   by="user:admin")
    package = packages.export(env, "gizli", private)
    packages.receive(env, package)
    packages.receive(env, _tampered(package))
    authz.grant(env, "book:kitap", "curate", BY)
    external = tmp_path / "erasures.jsonl"
    return env, dump(env), external


def erase_needle(env, key, external):
    out = erase_files(env, key, versions=[f"gizli@{content_id(env, 'gizli')}"])
    erasure.sync_external(env, external)
    return out


# --- N7 ------------------------------------------------------------------------------------------------------------

def test_a_restore_of_an_old_dump_brings_the_content_back_and_reapply_removes_it_again(world, key):
    env, before, external = world
    out = erase_needle(env, key, external)
    assert out["vacuum"] == "ok" and residue(env) == {}
    original = lines(env)
    restore(env, before)
    assert env.execute("SELECT count(*) FROM erasure").fetchone() == (0,)
    assert holds(dump_text(env)) and residue(env)  # the restore brought the needle back: the residue check fails
    done = reapply(env, key, external)
    assert done["changed"] and done["applied"] == [out["erasure"]] and done["vacuum"] == "ok"
    assert done["counts"]["note"] == 2 and done["counts"]["note_vector"] == 2 and done["counts"]["package_import"] == 2
    assert residue(env) == {}, residue(env)  # chunk, note, note_vector, answers, packages and pg_statistic
    assert holds(dump_text(env)) == 0
    assert env.execute("SELECT count(*) FROM package_import WHERE manifest IS NULL AND octet_length(package) > 0"
                       ).fetchone() == (0,)
    assert lines(env) == original  # the same records: same hashes and signatures, nothing signed again
    result = erasure.verify(env, key.public_key(), erasure.external_records(external))
    assert result["ok"] and result["external"] == "ok" and result["records"] == 1


def test_reapply_twice_changes_nothing_the_second_time(world, key):
    env, before, external = world
    erase_needle(env, key, external)
    restore(env, before)
    reapply(env, key, external)
    state = tables_state(env)
    again = reapply(env, key, external)
    assert again == {"changed": False, "applied": [], "counts": {}, "vacuum": "ok"}
    assert tables_state(env) == state and residue(env) == {}


def test_a_restore_that_is_newer_than_some_erasures_applies_only_the_missing_ones(world, key):
    env, before, external = world
    first = erase_needle(env, key, external)
    middle = dump(env)  # after the first erasure, before the second
    second = erase_files(env, key, **scope_of(env))
    erasure.sync_external(env, external)
    original = lines(env)
    restore(env, middle)
    assert [r["id"] for r in lines(env)] == [first["erasure"]]
    assert env.execute("SELECT count(*) FROM chunk WHERE path = %s AND erasure IS NULL", (RUNBOOK,)).fetchone()[0] > 0
    done = reapply(env, key, external)
    assert done["applied"] == [second["erasure"]] and set(done["counts"]) >= {"blob", "chunk"}
    assert "note" not in done["counts"] or done["counts"]["note"] == 0  # the first erasure was not done again
    assert env.execute("SELECT count(*) FROM chunk WHERE path = %s AND erasure IS NULL", (RUNBOOK,)).fetchone() == (0,)
    assert lines(env) == original and residue(env) == {}
    assert erasure.verify(env, key.public_key(), erasure.external_records(external))["ok"]


def test_a_vacuum_that_failed_is_run_again_by_the_same_command_and_a_failure_in_the_middle_changes_nothing(
        world, key, monkeypatch):
    env, before, external = world
    erase_needle(env, key, external)
    erase_files(env, key, **scope_of(env))
    erasure.sync_external(env, external)
    restore(env, before)
    state, real = tables_state(env), erasure._reapply_record
    calls = []

    def second_fails(conn, made, sealed):
        calls.append(sealed["id"])
        if len(calls) == 2:
            raise RuntimeError("stopped")
        return real(conn, made, sealed)
    monkeypatch.setattr(erasure, "_reapply_record", second_fails)
    with pytest.raises(RuntimeError):
        reapply(env, key, external)
    assert tables_state(env) == state and residue(env)  # all or none: the first record was rolled back too
    monkeypatch.setattr(erasure, "_reapply_record", real)

    def broken(conn, extended):
        raise psycopg.errors.InsufficientPrivilege("no")
    monkeypatch.setattr(erasure, "_rewrite_catalogs", broken)
    assert reapply(env, key, external)["vacuum"].startswith("failed")
    monkeypatch.undo()
    again = reapply(env, key, external)  # the records are in: the vacuum is not forgotten
    assert not again["changed"] and again["vacuum"] == "ok" and residue(env) == {}


def test_the_vacuum_of_a_later_reapply_covers_the_tables_of_an_earlier_one_that_stopped(world, key, tmp_path, monkeypatch):
    env, before, external = world
    erase_needle(env, key, external)
    middle = [json.loads(line) for line in external.read_text().splitlines()]
    erase_files(env, key, **scope_of(env))  # the second record touches other tables (blob, chunk of one file)
    erasure.sync_external(env, external)
    restore(env, before)
    first = tmp_path / "first.jsonl"
    write_copy(first, middle)
    monkeypatch.setattr(erasure, "_rewrite_catalogs", lambda conn, extended: (_ for _ in ()).throw(
        psycopg.errors.InsufficientPrivilege("no")))
    assert reapply(env, key, first)["vacuum"].startswith("failed")
    monkeypatch.undo()
    seen = []
    real = erasure._vacuum
    monkeypatch.setattr(erasure, "_vacuum", lambda conn, counts, rid: seen.append(set(counts)) or real(conn, counts, rid))
    done = reapply(env, key, external)
    assert len(done["applied"]) == 1 and done["vacuum"] == "ok"
    assert seen == [set(erasure.TOUCHED)]  # not only the tables that the new record changed


# --- what it refuses -----------------------------------------------------------------------------------------------

def refused(conn, key, path, match):
    state, rows = tables_state(conn), conn.execute("SELECT count(*) FROM chunk WHERE erasure IS NOT NULL").fetchone()
    with pytest.raises(ValueError, match=match):
        reapply(conn, key, path)
    assert tables_state(conn) == state
    assert conn.execute("SELECT count(*) FROM chunk WHERE erasure IS NOT NULL").fetchone() == rows


def test_a_changed_record_in_the_external_copy_is_refused(world, key):
    env, before, external = world
    erase_needle(env, key, external)
    restore(env, before)
    record = json.loads(external.read_text())
    record["basis"] = "other"
    write_copy(external, [record])
    refused(env, key, external, "give its hash")
    assert residue(env)  # nothing was erased


def test_an_external_copy_of_another_installation_is_refused(world, key, tmp_path):
    env, before, external = world
    erase_needle(env, key, external)
    restore(env, before)
    record = json.loads(external.read_text())
    made = erasure.body(datetime.fromisoformat(record["at"]), record["ordered_by"], record["basis"],
                        record["request_ref"], record["items"], record["summary"])
    resealed = erasure.seal(bytes.fromhex(record["prev"]), made, new_key(tmp_path / "other.pem"))
    write_copy(external, [{**record, "signer": resealed["signer"], "signature": resealed["signature"].hex()}])
    refused(env, key, external, "not signed by the installation key")
    assert residue(env)


def test_a_copy_that_lost_its_first_record_is_refused(world, key):
    env, before, external = world
    erase_needle(env, key, external)
    erase_files(env, key, **scope_of(env))
    erasure.sync_external(env, external)
    both = [json.loads(line) for line in external.read_text().splitlines()]
    restore(env, before)
    write_copy(external, both[1:])  # a chain cut at its start does not begin at the genesis
    refused(env, key, external, "does not link")
    assert residue(env)


def test_a_copy_that_ends_before_the_database_chain_is_refused(world, key):
    env, before, external = world
    erase_needle(env, key, external)
    erase_files(env, key, **scope_of(env))
    erasure.sync_external(env, external)
    both = [json.loads(line) for line in external.read_text().splitlines()]
    write_copy(external, both[:1])
    refused(env, key, external, "ends before the chain")


def test_a_database_chain_that_the_copy_does_not_continue_is_refused(world, key):
    env, before, external = world
    erase_needle(env, key, external)
    restore(env, before)
    erase_files(env, key, **scope_of(env))  # another first record in this database: the copy is not its chain
    refused(env, key, external, "not the start of the external copy")


def test_a_file_that_is_missing_is_an_error_and_changes_nothing(world, key, owner_cli, monkeypatch, tmp_path, capsys):
    env, before, external = world
    monkeypatch.setenv(signing.KEY_ENV, str(tmp_path / "k.pem"))
    erase_needle(env, key, external)
    restore(env, before)
    state = tables_state(env)
    assert cli.main(["erase", "reapply", "--from", str(tmp_path / "none.jsonl")]) == 2
    assert "none.jsonl" in capsys.readouterr().err
    assert tables_state(env) == state and residue(env)
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    assert cli.main(["erase", "reapply", "--from", str(empty)]) == 2  # an emptied copy is not "nothing to re-apply"
    assert "no erasure record" in capsys.readouterr().err
    with pytest.raises(ValueError, match="holds no record"):
        erasure.reapply(env, key, [])
    monkeypatch.delenv(signing.KEY_ENV)
    assert cli.main(["erase", "reapply", "--from", str(external)]) == 2  # no key: no check of the signatures
    assert tables_state(env) == state


# --- the command ---------------------------------------------------------------------------------------------------

def test_the_command_reapplies_prints_counts_and_says_nothing_to_reapply_the_second_time(world, key, owner_cli, monkeypatch,
                                                                                   tmp_path, capsys):
    env, before, external = world
    monkeypatch.setenv(signing.KEY_ENV, str(tmp_path / "k.pem"))
    erase_needle(env, key, external)
    restore(env, before)
    capsys.readouterr()
    assert cli.main(["erase", "reapply", "--from", str(external)]) == 0
    out = capsys.readouterr().out
    assert "re-applied: er_" in out and "note=2" in out and "vacuum: ok" in out and NEEDLE not in out
    assert residue(env) == {}
    assert cli.main(["erase", "reapply", "--from", str(external)]) == 0
    assert "nothing to re-apply" in capsys.readouterr().out
