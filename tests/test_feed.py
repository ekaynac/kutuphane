"""#293: `GET /v1/feed`, the Atom feed of the publications of the books that the caller may read: no file text, oldest
first, a page at a time after a cursor, an ETag that only the caller's own books change."""
import base64
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import pytest
from starlette.testclient import TestClient

from kutuphane import authz, catalog, feed, packages, server, signing
from conftest import licensed
from test_catalog_read import POLICY, client, library, publish  # noqa: F401 (fixtures)
from test_kstd import write_manifest
from test_server import PUBLIC, U, bearer, keys, verifier  # noqa: F401 (fixtures)

A = "{http://www.w3.org/2005/Atom}"


def entries(response) -> list[dict]:
    assert response.status_code == 200 and response.headers["content-type"].startswith("application/atom+xml")
    root = ET.fromstring(response.content)
    return [e.find(f"{{{feed.NS}}}publication").attrib for e in root.iter(f"{A}entry")]


def atom_ids(response) -> list[str]:
    return [e.find(f"{A}id").text for e in ET.fromstring(response.content).iter(f"{A}entry")]


def next_link(response) -> str | None:
    links = [link.get("href") for link in ET.fromstring(response.content).iter(f"{A}link") if link.get("rel") == "next"]
    return links[0] if links else None


def read_all(client, h, url="/v1/feed?limit=2"):
    """Every entry after `url`, their Atom ids, and the URL of the last (empty) page: the one a poller keeps."""
    seen, ids = [], []
    while True:
        page = client.get(url, headers=h)
        seen, ids, following = seen + entries(page), ids + atom_ids(page), next_link(page)
        if following is None:
            return seen, ids, url
        url = following


def grant_and_publish(conn, okf_dir, book):
    authz.grant(conn, f"book:{book}", "curate", "user:admin")
    publish(conn, okf_dir, book, approved_by="user:admin")
    authz.grant(conn, f"book:{book}", "read", U)


def test_the_feed_is_what_the_readable_books_alone_give(client, keys, okf_dir, conn):
    h = bearer(keys)
    first = client.get("/v1/feed", headers=h)
    assert [e["book"] for e in entries(first)] == ["kitap"] and b"gizli" not in first.content
    publish(conn, okf_dir, "gizli", approved_by="user:admin")  # a new version of a book the caller may not read
    again = client.get("/v1/feed", headers=h)
    assert again.content == first.content and again.headers["etag"] == first.headers["etag"]
    events = conn.execute("SELECT DISTINCT object FROM access_event WHERE action = 'read_feed' ORDER BY object")
    assert events.fetchall() == [("book:gunluk",), ("book:kitap",)]  # the readable book and journal, never gizli
    assert entries(client.get("/v1/feed", headers=bearer(keys, sub="mehmet"))) == []


def test_an_unreadable_book_and_no_book_give_the_same_feed(conn, conn_b, keys, verifier, okf_dir):
    """Two installations with the same readable publications; the second also has publications of a book that the
    caller may not read, before, between and after them. Every page is the same: body, cursor (next link), ETag."""
    write_manifest(okf_dir)
    at = "2100-01-01T00:00:0{}+00:00"  # fixed times after the real ones, the same in both installations

    def install(c, dsn, hidden):
        for book in ("kitap", "gizli") if hidden else ("kitap",):
            authz.grant(c, f"book:{book}", "curate", "user:admin")
            publish(c, okf_dir, book, approved_by="user:admin")
        authz.grant(c, "book:kitap", "read", U)
        columns = [n for (n,) in c.execute("SELECT column_name FROM information_schema.columns WHERE table_name = "
                                           "'publication' AND table_schema = current_schema() "
                                           "AND column_name NOT IN ('id', 'published_at')")]
        listed = ", ".join(columns)
        for book, seconds in [("kitap", 1), ("kitap", 3)] + ([("gizli", 0), ("gizli", 2), ("gizli", 4)] * hidden):
            c.execute(f"INSERT INTO publication ({listed}, published_at) SELECT {listed}, %s FROM publication "
                      "WHERE book = %s ORDER BY id LIMIT 1", (at.format(seconds), book))
        start = feed.cursor({"kitap": (datetime(2099, 12, 31, tzinfo=timezone.utc), 1)})
        app = server.create_app(dsn=dsn, verifier=verifier, bridge=None, model=None, public_url=PUBLIC)
        pages, url = [], f"/v1/feed?after={start}&limit=1"
        with TestClient(app) as client:
            while url:
                page = client.get(url, headers=bearer(keys))
                pages.append((page.status_code, page.content, page.headers["etag"]))
                url = next_link(page)
        return pages

    dsn = os.environ["KUTUPHANE_TEST_DSN"]
    alone = install(conn, dsn, hidden=False)
    beside = install(conn_b, dsn + "?options=-csearch_path%3Dinstall_b,public", hidden=True)
    assert len(alone) == 3 and alone == beside  # two pages of one entry, then the empty page


def test_a_publication_that_commits_later_is_never_behind_the_cursor(client, keys, okf_dir, conn, conn2):
    for book in ("early", "late"):
        authz.grant(conn, f"book:{book}", "curate", "user:admin")
        authz.grant(conn, f"book:{book}", "read", U)
    h = bearer(keys)
    with conn2.transaction():
        conn2.execute("SELECT now()")  # this transaction starts first ...
        publish(conn, okf_dir, "late", approved_by="user:admin")  # ... another one starts later and commits first
        seen, _, poll = read_all(client, h)
        assert [e["book"] for e in seen] == ["kitap", "late"]
        publish(conn2, okf_dir, "early", approved_by="user:admin")  # commits when the block ends
    assert [e["book"] for e in entries(client.get(poll, headers=h))] == ["early"]


def _future_copy(conn, book):
    """A publication of `book` one hour ahead of the clock: what a clock that went back leaves behind."""
    columns = [c for (c,) in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_name = "
                                          "'publication' AND table_schema = current_schema() "
                                          "AND column_name NOT IN ('id', 'published_at')")]
    listed = ", ".join(columns)
    conn.execute(f"INSERT INTO publication ({listed}, published_at) SELECT {listed}, now() + interval '1 hour' "
                 "FROM publication WHERE book = %s ORDER BY id LIMIT 1", (book,))


def test_another_books_publication_never_changes_a_publication(okf_dir, conn, library):
    """A publisher with `curate` on one book only: a hidden book's publication ahead of the clock changes neither
    the outcome nor the time of its publication."""
    _future_copy(conn, "gizli")
    authz.grant(conn, "book:sonra", "curate", "user:limited")
    before = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    publish(conn, okf_dir, "sonra", approved_by="user:limited")
    (at,) = conn.execute("SELECT published_at FROM publication WHERE book = 'sonra'").fetchone()
    assert before < at < before + timedelta(minutes=1)  # the clock, not the hidden time an hour ahead
    assert at < conn.execute("SELECT max(published_at) FROM publication WHERE book = 'gizli'").fetchone()[0]


def test_a_clock_behind_the_books_last_publication_still_gives_a_later_time(client, keys, okf_dir, conn):
    _future_copy(conn, "kitap")
    h = bearer(keys)
    seen, _, poll = read_all(client, h)
    assert [e["book"] for e in seen] == ["kitap", "kitap"]
    publish(conn, okf_dir, "kitap", approved_by="user:admin")
    (new,) = entries(client.get(poll, headers=h))
    assert datetime.fromisoformat(new["published_at"]) > datetime.fromisoformat(seen[-1]["published_at"])


def test_two_racing_publications_of_one_book_are_written_one_after_the_other(client, keys, okf_dir, conn, conn2):
    second = threading.Thread(target=publish, args=(conn, okf_dir, "kitap"), kwargs={"approved_by": "user:admin"})
    with conn2.transaction():
        publish(conn2, okf_dir, "kitap", approved_by="user:admin")  # holds the book row lock until the block ends
        second.start()
        second.join(timeout=2)
        assert second.is_alive()  # it waits for the book
    second.join(timeout=30)
    assert not second.is_alive()
    times = [datetime.fromisoformat(e["published_at"]) for e in entries(client.get("/v1/feed", headers=bearer(keys)))]
    assert len(times) == 3 and times == sorted(times) and len(set(times)) == 3


def test_the_feed_carries_no_file_text(client, keys, okf_dir):
    body = client.get("/v1/feed", headers=bearer(keys)).text
    lines = [line.strip() for f in Path(okf_dir).rglob("*.md")
             for line in f.read_text(encoding="utf-8").splitlines() if len(line.strip()) > 20]
    assert lines and not [line for line in lines if line in body]


def test_an_entry_has_the_publication_facts_of_the_book_list(client, keys, library):
    h = bearer(keys)
    pub = {b["book"]: b for b in client.get("/v1/books", headers=h).json()["books"]}["kitap"]["publication"]
    (entry,) = entries(client.get("/v1/feed", headers=h))
    assert entry == {"book": "kitap", "content_id": pub["content_id"], "profile_id": library.profile_id,
                     "published_at": pub["published_at"], "channel": pub["channel"],
                     "acceptance": pub["acceptance"]["kind"], "accepted_by": pub["acceptance"]["by"], "legacy": "false"}
    assert pub["issuer_key"] is None and pub["sequence"] is None  # absent attributes, as the entry shows


def test_the_feed_and_entry_ids_belong_to_the_installation(conn, library):
    rows = catalog.publication_log(conn, {"kitap"}, {}, 1)

    def ids(public_url):
        root = ET.fromstring(feed.atom(rows, 1, None, None, public_url))
        return [root.find(f"{A}id").text, *(e.find(f"{A}id").text for e in root.iter(f"{A}entry"))]
    here, there = ids("https://a.example"), ids("https://b.example")
    assert here[0] == "https://a.example/v1/feed" and not set(here) & set(there)


def test_pages_give_each_entry_once_oldest_first(client, keys, okf_dir, conn):
    for book in ("b1", "b2", "b3", "b4"):
        grant_and_publish(conn, okf_dir, book)
    h = bearer(keys)
    whole = entries(client.get("/v1/feed", headers=h))
    assert len(whole) == 5
    order = [(datetime.fromisoformat(e["published_at"]), e["book"]) for e in whole]
    assert order == sorted(order)
    seen, _, _ = read_all(client, h)
    assert seen == whole
    after = parse_qs(urlsplit(next_link(client.get("/v1/feed?limit=2", headers=h))).query)["after"][0]
    assert set(feed.parse_cursor(after)) == {whole[0]["book"], whole[1]["book"]}  # the last entry read, per book


def test_two_publications_with_the_same_key_are_both_read_across_a_page_boundary(client, keys, conn):
    columns = [c for (c,) in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_name = "
                                          "'publication' AND table_schema = current_schema() AND column_name <> 'id'")]
    listed = ", ".join(columns)
    conn.execute(f"INSERT INTO publication ({listed}) SELECT {listed} FROM publication WHERE book = 'kitap'")
    seen, ids, _ = read_all(client, bearer(keys), "/v1/feed?limit=1")
    assert len(seen) == 2 and seen[0] == seen[1] and len(set(ids)) == 2


def test_a_poller_gets_304_until_a_new_readable_version(client, keys, okf_dir, conn):
    h = bearer(keys)
    (last,) = catalog.publication_log(conn, {"kitap"}, {}, 2)  # the entry that the poller read last
    url = f"/v1/feed?after={feed.cursor({'kitap': (datetime.fromisoformat(last['published_at']), last['rank'])})}"
    empty = client.get(url, headers=h)
    assert entries(empty) == [] and next_link(empty) is None
    same = client.get(url, headers={**h, "If-None-Match": empty.headers["etag"]})
    assert same.status_code == 304 and same.content == b"" and same.headers["etag"] == empty.headers["etag"]
    assert "private" in same.headers["cache-control"]
    publish(conn, okf_dir, "gizli", approved_by="user:admin")  # not readable: the poller sees no change
    assert client.get(url, headers={**h, "If-None-Match": empty.headers["etag"]}).status_code == 304
    grant_and_publish(conn, okf_dir, "yeni")
    changed = client.get(url, headers={**h, "If-None-Match": empty.headers["etag"]})
    assert changed.status_code == 200 and [e["book"] for e in entries(changed)] == ["yeni"]


def _raw_cursor(state) -> str:
    return base64.urlsafe_b64encode(json.dumps(state).encode()).decode()


AT = "2026-12-16T00:00:00+00:00"


@pytest.mark.parametrize("params", [{"limit": "0"}, {"limit": "101"}, {"limit": "x"}, {"after": "not-a-cursor"},
                                    {"after": _raw_cursor([AT, 1])},  # not an object
                                    {"after": _raw_cursor({})},
                                    {"after": _raw_cursor({"a\u0000b": [AT, 1]})},  # NUL in the book
                                    {"after": _raw_cursor({"Kitap": [AT, 1]})},  # not a book slug
                                    {"after": _raw_cursor({"kitap": [AT, 0]})},
                                    {"after": _raw_cursor({"kitap": [AT, True]})},
                                    {"after": _raw_cursor({"kitap": ["2026-12-16T00:00:00", 1]})},  # no zone
                                    {"after": _raw_cursor({"kitap": ["9999-12-31T23:00:00-15:00", 1]})},  # past 9999
                                    {"after": base64.urlsafe_b64encode(b"[" * 3000).decode()},  # deep nesting
                                    {"after": "a" * 5000}])  # longer than any cursor
def test_a_bad_limit_or_cursor_is_400(client, keys, params):
    r = client.get("/v1/feed", params=params, headers=bearer(keys))
    assert r.status_code == 400 and "error" in r.json()


def test_a_cursor_time_with_any_offset_is_read_in_utc(client, keys):
    # +16:00 is outside what PostgreSQL reads as an offset; the cursor gives the database a UTC time
    r = client.get("/v1/feed", params={"after": _raw_cursor({"kitap": ["2000-01-01T00:00:00+16:00", 1]})},
                   headers=bearer(keys))
    assert r.status_code == 200 and [e["book"] for e in entries(r)] == ["kitap"]


def test_a_feed_covers_at_most_max_books_and_book_selects_them(client, keys, conn):
    for n in range(feed.MAX_BOOKS):  # with kitap and gunluk: more readable books than one feed takes
        conn.execute("INSERT INTO book (slug, title) VALUES (%s, %s)", (f"extra-{n}", f"Extra {n}"))
        authz.grant(conn, f"book:extra-{n}", "read", U)
    h = bearer(keys)
    many = client.get("/v1/feed", headers=h)
    assert many.status_code == 400 and f"select at most {feed.MAX_BOOKS} with book" in many.json()["error"]
    picked = client.get("/v1/feed", params=[("book", "kitap"), ("book", "extra-1")], headers=h)
    assert [e["book"] for e in entries(picked)] == ["kitap"]
    links = [link.get("href") for link in ET.fromstring(picked.content).findall(f"{A}link")]  # self and next
    assert len(links) == 2 and all(parse_qs(urlsplit(link).query)["book"] == ["kitap", "extra-1"] for link in links)


def test_selecting_an_unreadable_book_is_selecting_a_missing_one(client, keys):
    h = bearer(keys)
    hidden = client.get("/v1/feed", params={"book": "gizli"}, headers=h)
    missing = client.get("/v1/feed", params={"book": "yok"}, headers=h)
    assert entries(hidden) == entries(missing) == []
    assert hidden.content.replace(b"gizli", b"yok") == missing.content


def test_every_read_is_logged_also_an_empty_page_and_a_304(client, keys, conn):
    h = bearer(keys)
    _, _, poll = read_all(client, h)
    count = lambda: conn.execute("SELECT count(*) FROM access_event WHERE action = 'read_feed'").fetchone()[0]
    before = count()
    empty = client.get(poll, headers=h)
    client.get(poll, headers={**h, "If-None-Match": empty.headers["etag"]})
    assert count() == before + 4  # two readable books (kitap, the journal gunluk) in the feed, two reads


def test_a_read_with_no_readable_book_is_logged_without_a_book(client, keys, conn):
    h = bearer(keys, sub="mehmet")
    empty = client.get("/v1/feed", headers=h)
    assert entries(empty) == []
    assert client.get("/v1/feed", headers={**h, "If-None-Match": empty.headers["etag"]}).status_code == 304
    rows = conn.execute("SELECT principal, object, allowed, reason FROM access_event WHERE action = 'read_feed'")
    assert rows.fetchall() == [("user:mehmet", "feed", False, "no book in the feed")] * 2


def test_a_cursor_of_the_most_books_with_long_names_is_accepted_and_fits_a_request_line():
    state = {f"{n:02d}" + "a" * 61: (datetime(2026, 12, 16, 12, 0, 0, 123456, tzinfo=timezone.utc), 2**31)
             for n in range(feed.MAX_BOOKS)}
    text = feed.cursor(state)
    url = "/v1/feed?" + "&".join(f"book={b}" for b in state) + f"&after={text}&limit=100"
    assert feed.parse_cursor(text) == state and len(url) < 8192


def test_rights_that_change_during_the_read_give_409(client, keys, monkeypatch):
    real, calls = server._readable, []

    def changing(verdict):
        calls.append(1)
        return real(verdict) | ({"yeni"} if len(calls) > 1 else set())  # a right that arrives between the decisions
    monkeypatch.setattr(server, "_readable", changing)
    r = client.get("/v1/feed", headers=bearer(keys))
    assert r.status_code == 409 and r.json() == {"error": "authorization changed during the request; retry"}


def test_an_imported_package_shows_its_key_and_sequence(conn, conn_b, okf_dir, tmp_path):
    authz.grant(conn, "book:kitap", "curate", "user:admin")
    authz.grant(conn_b, "book:kitap", "curate", "user:x")
    publish(conn, licensed(okf_dir), "kitap", approved_by="user:admin")
    info = signing.generate(tmp_path / "a.key")
    packages.trust(conn_b, open(info["public_key"], "rb").read(), expected_fingerprint=info["fingerprint"],
                   name="A", by="user:admin")
    received = packages.receive(conn_b, packages.export(conn, "kitap", signing.load_private(tmp_path / "a.key")))
    packages.approve(conn_b, received["id"], by="user:x", policy=POLICY)
    (row,) = catalog.publication_log(conn_b, {"kitap"}, {}, 10)
    (entry,) = [e.find(f"{{{feed.NS}}}publication").attrib
                for e in ET.fromstring(feed.atom([row], 10, None, None, PUBLIC)).iter(f"{A}entry")]
    assert entry["channel"] == "import" and entry["acceptance"] == "operator_cli" and entry["accepted_by"] == "user:x"
    assert entry["issuer_key"] == info["fingerprint"] and entry["sequence"] == str(received["sequence"])


def test_the_feed_needs_a_token(client):
    assert client.get("/v1/feed").status_code == 401
