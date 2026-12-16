"""#293: `GET /v1/feed`, the Atom feed of the publications of the books that the caller may read: no file text, oldest
first, a page at a time after a cursor, an ETag that only the caller's own books change."""
import base64
import json
import os
import threading
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import pytest
from starlette.testclient import TestClient

from kutuphane import authz, catalog, feed, server
from test_catalog_read import client, library, publish  # noqa: F401 (fixtures)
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
    events = conn.execute("SELECT DISTINCT object FROM access_event WHERE action = 'read_feed'").fetchall()
    assert events == [("book:kitap",)]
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
        start = feed.cursor({"published_at": "2099-12-31T00:00:00+00:00", "book": "a", "content_id": "ct_" + "0" * 64,
                             "profile_id": "pf_" + "0" * 64, "rank": 1})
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


def test_a_clock_not_later_than_the_last_publication_refuses_to_publish(client, keys, okf_dir, conn):
    """The last publication is ahead of the clock (a clock that went back): a new publication is refused, and nothing
    is written, so its time is never taken from other books' publications and never falls behind a cursor."""
    columns = [c for (c,) in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_name = "
                                          "'publication' AND table_schema = current_schema() "
                                          "AND column_name NOT IN ('id', 'published_at')")]
    listed = ", ".join(columns)
    conn.execute(f"INSERT INTO publication ({listed}, published_at) SELECT {listed}, now() + interval '1 hour' "
                 "FROM publication WHERE book = 'kitap'")
    authz.grant(conn, "book:sonra", "curate", "user:admin")
    with pytest.raises(ValueError, match="server clock is not later than the last publication"):
        publish(conn, okf_dir, "sonra", approved_by="user:admin")
    assert conn.execute("SELECT count(*) FROM publication WHERE book = 'sonra'").fetchone() == (0,)
    assert conn.execute("SELECT current_content FROM book WHERE slug = 'sonra'").fetchone() in (None, (None,))


def test_two_racing_publications_are_written_one_after_the_other(client, keys, okf_dir, conn, conn2):
    for book in ("ilk", "ikinci"):
        authz.grant(conn, f"book:{book}", "curate", "user:admin")
        authz.grant(conn, f"book:{book}", "read", U)
    second = threading.Thread(target=publish, args=(conn, okf_dir, "ikinci"), kwargs={"approved_by": "user:admin"})
    with conn2.transaction():
        publish(conn2, okf_dir, "ilk", approved_by="user:admin")  # holds the publication lock until the block ends
        second.start()
        second.join(timeout=2)
        assert second.is_alive()  # it waits for the lock
    second.join(timeout=30)
    assert not second.is_alive()
    times = {e["book"]: datetime.fromisoformat(e["published_at"])
             for e in entries(client.get("/v1/feed", headers=bearer(keys)))}
    assert times["ikinci"] > times["ilk"]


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
    rows = catalog.publication_log(conn, {"kitap"}, None, 1)

    def ids(public_url):
        root = ET.fromstring(feed.atom(rows, 1, None, public_url))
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
    assert feed.parse_cursor(after)[1] == whole[1]["book"]


def test_two_publications_with_the_same_key_are_both_read_across_a_page_boundary(client, keys, conn):
    columns = [c for (c,) in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_name = "
                                          "'publication' AND table_schema = current_schema() AND column_name <> 'id'")]
    listed = ", ".join(columns)
    conn.execute(f"INSERT INTO publication ({listed}) SELECT {listed} FROM publication WHERE book = 'kitap'")
    seen, ids, _ = read_all(client, bearer(keys), "/v1/feed?limit=1")
    assert len(seen) == 2 and seen[0] == seen[1] and len(set(ids)) == 2


def test_a_poller_gets_304_until_a_new_readable_version(client, keys, okf_dir, conn):
    h = bearer(keys)
    (last,) = catalog.publication_log(conn, {"kitap"}, None, 2)  # the entry that the poller read last
    url = f"/v1/feed?after={feed.cursor(last)}"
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


def _raw_cursor(*key) -> str:
    return base64.urlsafe_b64encode(json.dumps(list(key)).encode()).decode()


AT, CT, PF = "2026-12-16T00:00:00+00:00", "ct_" + "0" * 64, "pf_" + "0" * 64


@pytest.mark.parametrize("params", [{"limit": "0"}, {"limit": "101"}, {"limit": "x"}, {"after": "not-a-cursor"},
                                    {"after": "WyIyMDI2LTEyLTE2Il0"},  # a JSON list of one value
                                    {"after": _raw_cursor(AT, "a\u0000b", CT, PF, 1)},  # NUL in the book
                                    {"after": _raw_cursor(AT, "kitap", "ct_x", PF, 1)},
                                    {"after": _raw_cursor(AT, "kitap", CT, "pl_" + "0" * 64, 1)},
                                    {"after": _raw_cursor(AT, "kitap", CT, PF, 0)},
                                    {"after": _raw_cursor("2026-12-16T00:00:00", "kitap", CT, PF, 1)}])  # no zone
def test_a_bad_limit_or_cursor_is_400(client, keys, params):
    r = client.get("/v1/feed", params=params, headers=bearer(keys))
    assert r.status_code == 400


def test_the_feed_needs_a_token(client):
    assert client.get("/v1/feed").status_code == 401
