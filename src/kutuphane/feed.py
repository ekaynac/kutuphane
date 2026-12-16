"""#293: the publication feed, an Atom feed (RFC 4287) of the publications of the books that the reader may read,
oldest first, a page at a time after a cursor (RFC 5005 `next`). It carries no file text: an entry names the book,
the version and who accepted it, with the same facts as the `publication` object of `GET /v1/books`. Stage 1 of the
feed and subscription model (#239).

The cursor keeps, for each book, the last entry that the reader got: {book: [published_at, rank]}. Each book writes
its publications one at a time with growing times (catalog.publish), so progress per book never passes a publication
that commits later, and no other book takes part in it."""
import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

from . import ids

ATOM, NS = "http://www.w3.org/2005/Atom", "urn:kutuphane:feed:1"
PAGE, MAX_PAGE = 50, 100
MAX_BOOKS = 25  # books in one feed and its cursor: 25 slugs of 63 characters, as `book` and in `after`, fit 8 KiB
MAX_CURSOR = 4096  # characters of `after`; the largest cursor that the server makes (MAX_BOOKS long slugs) is ~3.9 K
EMPTY_UPDATED = "1970-01-01T00:00:00+00:00"  # Atom needs `updated`; a page with no entry has nothing newer
_SLUG = re.compile(ids.SLUG)
ET.register_namespace("", ATOM)
ET.register_namespace("k", NS)


def cursor(state: dict) -> str:
    """The `after` text of {book: (published_at as datetime, rank)}."""
    body = {book: [at.astimezone(timezone.utc).isoformat(), rank] for book, (at, rank) in sorted(state.items())}
    return base64.urlsafe_b64encode(json.dumps(body, separators=(",", ":")).encode()).decode().rstrip("=")


def parse_cursor(text: str) -> dict:
    """The `after` of a request: {book: (published_at in UTC, rank)}. Anything else is a `ValueError`."""
    try:
        if len(text) > MAX_CURSOR:
            raise ValueError
        state = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
        if not (isinstance(state, dict) and 1 <= len(state) <= MAX_BOOKS):
            raise ValueError
        out = {}
        for book, value in state.items():
            if not (_SLUG.fullmatch(book) and isinstance(value, list) and len(value) == 2
                    and isinstance(value[0], str) and type(value[1]) is int and 1 <= value[1] <= 2**31):
                raise ValueError
            at = datetime.fromisoformat(value[0])
            if at.tzinfo is None:
                raise ValueError
            out[book] = (at.astimezone(timezone.utc), value[1])  # UTC: any offset that Python reads is safe for SQL
    except (ValueError, OverflowError, RecursionError):  # also bad base64, UTF-8 or JSON, deep nesting, a bad time
        raise ValueError("after is not a cursor of this feed") from None
    return out


def _id_key(entry: dict) -> list:
    return [entry["published_at"], entry["book"], entry["content_id"], entry["profile_id"], entry["rank"]]


def atom(entries: list[dict], limit: int, after: str | None, following: str | None, public_url: str,
         selected: list[str] | None = None) -> bytes:
    """The feed document of one page. `following`: the cursor after this page, for the `next` link (a page with
    entries has one, so a poller always has a cursor to keep; an empty page has nothing new). `selected`: the `book`
    values of the request, kept in both links. `public_url` makes the feed id and the entry ids unique to this
    installation (RFC 4287 4.2.6)."""
    def href(cursor_text):
        query = [("book", b) for b in selected or ()] + [("after", cursor_text)] * (cursor_text is not None)
        return "/v1/feed?" + urlencode(query + [("limit", limit)])

    def el(parent, tag, text=None, ns=ATOM, **attrs):
        e = ET.SubElement(parent, f"{{{ns}}}{tag}", {k: v for k, v in attrs.items() if v is not None})
        e.text = text
        return e

    feed_id = public_url.rstrip("/") + "/v1/feed"
    root = ET.Element(f"{{{ATOM}}}feed")
    el(root, "id", feed_id)
    el(root, "title", "Kütüphane publications")
    el(root, "updated", entries[-1]["published_at"] if entries else EMPTY_UPDATED)
    el(el(root, "author"), "name", "Kütüphane")
    el(root, "link", rel="self", href=href(after))
    if following is not None:
        el(root, "link", rel="next", href=href(following))
    for p in entries:
        acceptance = p["acceptance"]
        entry = el(root, "entry")
        el(entry, "id", "urn:kutuphane:publication:"
           + hashlib.sha256(json.dumps([feed_id, *_id_key(p)]).encode()).hexdigest())
        el(entry, "title", f"{p['book']}: version {p['content_id']}")
        el(entry, "updated", p["published_at"])
        el(entry, "published", p["published_at"])
        el(entry, "link", rel="alternate", href=f"/v1/books/{p['book']}/files")
        el(entry, "summary", f"Accepted by {acceptance['by']} ({acceptance['kind']})" if acceptance["by"]
           else f"Acceptance: {acceptance['kind']}")
        el(entry, "publication", ns=NS, book=p["book"], content_id=p["content_id"], profile_id=p["profile_id"],
           published_at=p["published_at"], channel=p["channel"], acceptance=acceptance["kind"],
           accepted_by=acceptance["by"], legacy="true" if acceptance["legacy"] else "false",
           issuer_key=p["issuer_key"], sequence=None if p["sequence"] is None else str(p["sequence"]))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
