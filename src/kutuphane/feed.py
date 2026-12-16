"""#293: the publication feed, an Atom feed (RFC 4287) of the publications of the books that the reader may read,
newest first, a page at a time (RFC 5005 `next`). It carries no file text: an entry names the book, the version and
who accepted it, with the same facts as the `publication` object of `GET /v1/books`. Stage 1 of the feed and
subscription model (#239)."""
import base64
import hashlib
import json
from datetime import datetime
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

ATOM, NS = "http://www.w3.org/2005/Atom", "urn:kutuphane:feed:1"
PAGE, MAX_PAGE = 50, 100
EMPTY_UPDATED = "1970-01-01T00:00:00+00:00"  # Atom needs `updated`; a feed with no entry has nothing newer
ET.register_namespace("", ATOM)
ET.register_namespace("k", NS)


def _key(entry: dict) -> list[str]:
    return [entry["published_at"], entry["book"], entry["content_id"], entry["profile_id"]]


def cursor(entry: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(_key(entry), separators=(",", ":")).encode()).decode().rstrip("=")


def parse_cursor(text: str) -> tuple:
    """The `before` of a request: (published_at, book, content_id, profile_id). Anything else is a `ValueError`."""
    try:
        key = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
        if not (isinstance(key, list) and len(key) == 4 and all(isinstance(k, str) for k in key)):
            raise ValueError
        at = datetime.fromisoformat(key[0])
        if at.tzinfo is None:
            raise ValueError
    except ValueError:  # also bad base64 (binascii.Error), bad UTF-8 and bad JSON
        raise ValueError("before is not a cursor of this feed") from None
    return (at, *key[1:])


def atom(entries: list[dict], more: bool, limit: int, before: str | None) -> bytes:
    """The feed document of one page. `more`: a next page exists (its link starts after the last entry)."""
    def el(parent, tag, text=None, ns=ATOM, **attrs):
        e = ET.SubElement(parent, f"{{{ns}}}{tag}", {k: v for k, v in attrs.items() if v is not None})
        e.text = text
        return e

    root = ET.Element(f"{{{ATOM}}}feed")
    el(root, "id", "urn:kutuphane:feed")
    el(root, "title", "Kütüphane publications")
    el(root, "updated", entries[0]["published_at"] if entries else EMPTY_UPDATED)
    el(el(root, "author"), "name", "Kütüphane")
    query = {"before": before, "limit": limit}
    el(root, "link", rel="self", href="/v1/feed?" + urlencode({k: v for k, v in query.items() if v is not None}))
    if more:
        el(root, "link", rel="next", href="/v1/feed?" + urlencode({"before": cursor(entries[-1]), "limit": limit}))
    for p in entries:
        acceptance = p["acceptance"]
        entry = el(root, "entry")
        el(entry, "id", "urn:kutuphane:publication:" + hashlib.sha256(json.dumps(_key(p)).encode()).hexdigest())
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
