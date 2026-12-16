"""#293: `GET /v1/feed`, the Atom feed of the publications of the books that the caller may read: no file text, newest
first, a page at a time, an ETag that only the caller's own books change."""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import pytest

from kutuphane import authz, feed
from test_catalog_read import client, library, publish  # noqa: F401 (fixtures)
from test_server import U, bearer, keys, verifier  # noqa: F401 (fixtures)

A = "{http://www.w3.org/2005/Atom}"


def entries(response) -> list[dict]:
    assert response.status_code == 200 and response.headers["content-type"].startswith("application/atom+xml")
    root = ET.fromstring(response.content)
    return [e.find(f"{{{feed.NS}}}publication").attrib for e in root.iter(f"{A}entry")]


def next_link(response) -> str | None:
    links = [link.get("href") for link in ET.fromstring(response.content).iter(f"{A}link") if link.get("rel") == "next"]
    return links[0] if links else None


def test_the_feed_shows_only_readable_books_and_another_books_version_changes_nothing(client, keys, okf_dir, conn):
    h = bearer(keys)
    first = client.get("/v1/feed", headers=h)
    assert [e["book"] for e in entries(first)] == ["kitap"] and b"gizli" not in first.content
    publish(conn, okf_dir, "gizli", approved_by="user:admin")  # a new version of a book the caller may not read
    again = client.get("/v1/feed", headers=h)
    assert again.content == first.content and again.headers["etag"] == first.headers["etag"]
    events = conn.execute("SELECT DISTINCT object FROM access_event WHERE action = 'read_feed'").fetchall()
    assert events == [("book:kitap",)]
    assert entries(client.get("/v1/feed", headers=bearer(keys, sub="mehmet"))) == []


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


def test_pages_give_each_entry_once_newest_first(client, keys, okf_dir, conn):
    for book in ("b1", "b2", "b3", "b4"):
        authz.grant(conn, f"book:{book}", "curate", "user:admin")
        publish(conn, okf_dir, book, approved_by="user:admin")
        authz.grant(conn, f"book:{book}", "read", U)
    h = bearer(keys)
    whole = entries(client.get("/v1/feed", headers=h))
    assert len(whole) == 5
    order = [(e["published_at"], e["book"]) for e in whole]
    assert order == sorted(order, reverse=True)
    seen, url = [], "/v1/feed?limit=2"
    while url:
        page = client.get(url, headers=h)
        seen += entries(page)
        url = next_link(page)
    assert seen == whole
    before = parse_qs(urlsplit(next_link(client.get("/v1/feed?limit=2", headers=h))).query)["before"][0]
    assert feed.parse_cursor(before)[1] == whole[1]["book"]


def test_an_unchanged_feed_is_304_and_a_new_readable_version_changes_the_etag(client, keys, okf_dir, conn):
    h = bearer(keys)
    etag = client.get("/v1/feed", headers=h).headers["etag"]
    same = client.get("/v1/feed", headers={**h, "If-None-Match": etag})
    assert same.status_code == 304 and same.content == b"" and same.headers["etag"] == etag
    assert "private" in same.headers["cache-control"]
    authz.grant(conn, "book:yeni", "curate", "user:admin")
    publish(conn, okf_dir, "yeni", approved_by="user:admin")
    authz.grant(conn, "book:yeni", "read", U)
    changed = client.get("/v1/feed", headers={**h, "If-None-Match": etag})
    assert changed.status_code == 200 and changed.headers["etag"] != etag
    assert {e["book"] for e in entries(changed)} == {"kitap", "yeni"}


@pytest.mark.parametrize("params", [{"limit": "0"}, {"limit": "101"}, {"limit": "x"}, {"before": "not-a-cursor"},
                                    {"before": "WyIyMDI2LTEyLTE2Il0"}])  # a JSON list of one value
def test_a_bad_limit_or_cursor_is_400(client, keys, params):
    r = client.get("/v1/feed", params=params, headers=bearer(keys))
    assert r.status_code == 400


def test_the_feed_needs_a_token(client):
    assert client.get("/v1/feed").status_code == 401
