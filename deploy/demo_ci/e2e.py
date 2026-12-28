#!/usr/bin/env python3
"""End-to-end test of the showcase stack (demo/: db + core + web) through the `web` service. Standard library only.

    python3 deploy/demo_ci/e2e.py check   # a fresh stack: health, personas, rights, records, MCP, feed
    python3 deploy/demo_ci/e2e.py web-restart   # after `docker compose restart web` on a seeded stack
    python3 deploy/demo_ci/e2e.py reset   # after the stack was started with compose.reset.yml: the nightly reset

The stack comes from deploy/demo_ci/compose.override.yml (stub model bridge, web on 127.0.0.1:18080, DEMO_TABAN
/poc/kutuphane/). Exit 0: all checks passed. Exit 1: the first failed check, with its name and the answer.
"""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("DEMO_URL", "http://127.0.0.1:18080/poc/kutuphane/")
READY_TIMEOUT = int(os.environ.get("DEMO_READY_TIMEOUT", "300"))
ALL_BOOKS = ["ajan-defteri", "ik-el-kitabi", "sirket-el-kitabi", "tanitim", "tedarikci-paketi", "teknik-notlar"]
GUEST_BOOK = "tanitim"
GUEST_FILES = ["hakkimizda.md", "hizmetler.md", "iletisim-ve-ziyaret.md"]   # all that the guest may read (#305)
SUPPLIER_QUESTION = "Tedarikçi seçerken hangi şartlar aranır?"
SUPPLIER_TEXT = ["yüzde 95", "ISO 9001", "500.000", "mali tablo", "deneme sipariş"]   # only in tedarikci-secimi.md
# each sample question of the page (static/sorular.json) and the file with its answer
SAMPLE_QUESTIONS = {
    "Şirket hangi hizmetleri veriyor?": (GUEST_BOOK, "hizmetler.md"),
    SUPPLIER_QUESTION: ("sirket-el-kitabi", "politika/tedarikci-secimi.md"),
    "Uzaktan çalışma kuralları nelerdir?": ("sirket-el-kitabi", "politika/uzaktan-calisma.md"),
    "Kişisel veriler ne kadar süre saklanır?": ("sirket-el-kitabi", "politika/veri-saklama.md"),
    "Maaş bantları nelerdir?": ("ik-el-kitabi", "maas-bantlari.md"),
}
NO_AI_INPUT = "maas-bantlari.md"   # ai_input n: Ayşe reads it, and no answer uses it
PASSED = 0


class Failed(AssertionError):
    pass


def call(method: str, path: str, body=None, timeout: int = 60):
    """-> (status, bytes). A connection error gives (0, b'')."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method, headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except OSError:
        return 0, b""


def jcall(method: str, path: str, body=None):
    status, raw = call(method, path, body)
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw[:200].decode("utf-8", "replace")


def ok(name: str, condition, detail=None) -> None:
    global PASSED
    if not condition:
        raise Failed(f"FAIL {name}: {str(detail)[:500]}")
    PASSED += 1
    print(f"ok   {name}")


def ready_wait(expect_503: bool) -> bool:
    """Poll `saglik` until 200. Returns True when a 503 was seen first."""
    deadline = time.time() + READY_TIMEOUT
    seen_503 = False
    while time.time() < deadline:
        status, _ = call("GET", "saglik", timeout=5)
        if status == 200:
            return seen_503
        seen_503 = seen_503 or status == 503
        time.sleep(1)
    raise Failed(f"FAIL saglik: not 200 in {READY_TIMEOUT} s (last seen 503: {seen_503})")


def settle(persona: str, body: dict):
    """Ask, and wait for the end of the job: (status, result with its job_id), or the answer that refused it."""
    status, started = jcall("POST", f"api/k/{persona}/v1/ask", body)
    if status != 202:
        return status, started
    for _ in range(60):
        status, job = jcall("GET", f"api/k/{persona}/v1/jobs/{started['job_id']}")
        if job["status"] not in ("queued", "running"):
            break
        time.sleep(1)
    if job["status"] != "succeeded":
        return status, job
    status, result = jcall("GET", f"api/k/{persona}/v1/jobs/{started['job_id']}/result")
    return status, {**result, "job_id": started["job_id"]} if status == 200 else result


def ask(persona: str, question: str) -> dict:
    status, result = settle(persona, {"question": question})
    ok(f"ask {persona}: result answered with a citation",
       status == 200 and result.get("status") == "answered" and result["body"] and result["evidence"], (status, result))
    return result


def leaks(answer, sent: str = "") -> list[str]:
    """What an answer to the guest shows of the staff books: the supplier rules, a file path or a book name. A name
    that the caller sent is not a leak when the answer repeats it."""
    text = (answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)).casefold()
    names = [n for n in [*ALL_BOOKS, "tedarikci-secimi", "politika/"] if n != GUEST_BOOK and n not in sent]
    return [t for t in [*SUPPLIER_TEXT, *names] if t.casefold() in text]


def sample_questions() -> None:
    """#305: each sample question, by search and by `ask`, as Ayşe and as the guest."""
    status, listed = jcall("GET", "static/sorular.json")
    ok("samples: this test knows every sample question of the page", status == 200
       and sorted(listed) == sorted(SAMPLE_QUESTIONS), (status, listed))
    for question, (book, path) in SAMPLE_QUESTIONS.items():
        search = f"search?q={urllib.parse.quote(question)}&k=20"

        def is_answer(citation: str) -> bool:
            return citation.startswith(f"{book}@") and f"/{path}#" in citation
        status, found = jcall("GET", f"api/k/ayse/v1/{search}")
        ok(f"samples: ayse finds {path}", status == 200 and any(is_answer(r["citation"]) for r in found["results"]),
           (status, found))
        status, found = jcall("GET", f"api/k/misafir/v1/{search}")
        cited = [r["citation"] for r in found["results"]] if status == 200 else []
        ok(f"samples: the guest finds public passages only ({path})", status == 200 and not leaks(found)
           and all(c.startswith(f"{GUEST_BOOK}@") for c in cited)
           and any(map(is_answer, cited)) == (book == GUEST_BOOK), (status, found))

        # the stub model cites the first passage that it gets, so the book is the most that an answer can prove
        status, theirs = settle("ayse", {"question": question, "book": [book]})
        cited = [e["citation"] for e in theirs["evidence"]] if status == 200 and "evidence" in theirs else []
        ok(f"samples: ayse gets an answer from {book}", theirs.get("status") == "answered" and cited
           and all(c.startswith(f"{book}@") and NO_AI_INPUT not in c for c in cited), (status, theirs))
        status, own = settle("misafir", {"question": question})
        ok(f"samples: the guest's answer has public sources only ({path})",
           status == 200 and own["status"] in ("answered", "not_in_library") and not leaks(own)
           and all(e["citation"].startswith(f"{GUEST_BOOK}@") for e in own["evidence"]), (status, own))


def guest_isolation() -> None:
    """#305: no read route gives the guest a staff document. Ayşe makes the same calls first, so an empty stack or a
    changed document fails the test and does not pass it."""
    q = urllib.parse.quote
    ayse, guest = "api/k/ayse/v1/", "api/k/misafir/v1/"

    status, listing = jcall("GET", f"{guest}books/{GUEST_BOOK}/files")
    ok("guest: reads exactly the public files", status == 200
       and sorted(f["path"] for f in listing["files"] if f["path"] != "kstd.yaml") == GUEST_FILES, (status, listing))
    for path in GUEST_FILES:
        status, raw = call("GET", f"{guest}files/{GUEST_BOOK}/{listing['content_id']}/{path}")
        ok(f"guest: opens {path}, which has no staff content", status == 200 and not leaks(raw.decode()), raw[:200])

    search = f"search?q={q(SUPPLIER_QUESTION)}&k=20"
    status, found = jcall("GET", f"{ayse}{search}&book=sirket-el-kitabi")
    hits = [r for r in found["results"] if "tedarikci-secimi.md" in r["citation"]] if status == 200 else []
    ok("ayse: search finds the supplier rules", hits, (status, found))
    handle = hits[0]["citation"]
    ok("ayse: opens the supplier passage", jcall("GET", f"{ayse}citation?handle={q(handle)}")[0] == 200)

    # every file of every staff book, by its address and by the list of its book
    for book in [b for b in ALL_BOOKS if b not in (GUEST_BOOK, "ajan-defteri")]:
        status, files = jcall("GET", f"{ayse}books/{book}/files")
        ok(f"ayse: lists {book}", status == 200 and files["files"], (status, files))
        status, body = jcall("GET", f"{guest}books/{book}/files")
        ok(f"guest: no file list of {book}", status in (403, 404) and not leaks(body, book), (status, body))
        for path in [f["path"] for f in files["files"]]:
            address = f"files/{book}/{files['content_id']}/{path}"
            staff, raw = call("GET", ayse + address)
            status, body = jcall("GET", guest + address)
            ok(f"guest: no {book}/{path}", staff == 200 and status in (403, 404) and not leaks(body, address),
               (staff, status, body))
            if path.endswith("tedarikci-secimi.md"):
                text = raw.decode()
                ok("ayse: the supplier rules have the texts that this test looks for",
                   all(t.casefold() in text.casefold() for t in SUPPLIER_TEXT), text)

    status, body = jcall("GET", f"{guest}citation?handle={q(handle)}")
    ok("guest: no supplier passage by its citation", status in (403, 404) and not leaks(body, handle), (status, body))
    status, body = jcall("GET", guest + search)
    ok("guest: search gives public passages only", status == 200 and not leaks(body)
       and all(r["citation"].startswith(f"{GUEST_BOOK}@") for r in body["results"]), (status, body))
    status, body = jcall("GET", f"{guest}{search}&book=sirket-el-kitabi")
    ok("guest: search in the staff book gives nothing",
       (status in (403, 404) or (status == 200 and not body["results"])) and not leaks(body, "sirket-el-kitabi"),
       (status, body))
    status, raw = call("GET", f"{guest}feed")
    text = raw.decode("utf-8", "replace")
    ok("guest: the feed has the public book only", status == 200 and GUEST_BOOK in text and not leaks(text), (status, text[:300]))
    status, raw = call("GET", f"{guest}feed?book=sirket-el-kitabi")
    text = raw.decode("utf-8", "replace")
    ok("guest: the feed of the staff book gives nothing", (status in (403, 404) or (status == 200 and "<entry" not in text))
       and not leaks(text, "sirket-el-kitabi"), (status, text[:300]))
    status, body = jcall("GET", f"{guest}notes?book=ajan-defteri&sets=current&sets=open")
    ok("guest: no notes of the agent journal", (status in (403, 404) or (status == 200 and not body["items"]))
       and not leaks(body, "ajan-defteri"), (status, body))

    # answers: the own one of the guest, and the one of Ayşe by its ids
    theirs = ask("ayse", SUPPLIER_QUESTION)
    ok("ayse: the answer has a staff source", any(not e["citation"].startswith(f"{GUEST_BOOK}@")
                                                  for e in theirs["evidence"]), theirs)
    for path in (f"answers/{theirs['id']}", f"jobs/{theirs['job_id']}", f"jobs/{theirs['job_id']}/result"):
        ok(f"ayse: opens {path.split('/')[0]} by id", jcall("GET", ayse + path)[0] == 200)
        status, body = jcall("GET", guest + path)
        ok(f"guest: {path.replace(theirs['id'], '<id>').replace(theirs['job_id'], '<id>')} of ayse is not found",
           status in (403, 404) and not leaks(body), (status, body))
    status, own = settle("misafir", {"question": SUPPLIER_QUESTION})   # a failed job has no `evidence` and stops here
    ok("guest: the answer to the supplier question has public sources only",
       status == 200 and own["status"] in ("answered", "not_in_library") and not leaks(own)
       and all(e["citation"].startswith(f"{GUEST_BOOK}@") for e in own["evidence"]), (status, own))
    status, own = settle("misafir", {"question": SUPPLIER_QUESTION, "book": ["sirket-el-kitabi"]})
    ok("guest: an ask in the staff book gives nothing",
       (status in (403, 404) or (status == 200 and own["status"] == "not_in_library" and not own["evidence"]))
       and not leaks(own, "sirket-el-kitabi"), (status, own))

    # the record screens show book names to every visitor, and never the text of a document
    for path in ("api/durum", "api/kayit/model-calls?limit=200", "api/kayit/silmeler", "api/hikaye/paket"):
        status, body = jcall("GET", path)
        text = json.dumps(body, ensure_ascii=False).casefold()
        ok(f"records: {path.split('?')[0]} has no document text",
           status == 200 and not [t for t in SUPPLIER_TEXT if t.casefold() in text], (status, text[:300]))


def model_calls(after: int = 0) -> list[dict]:
    """The rows of model_call with an id above `after`, oldest first."""
    status, body = jcall("GET", "api/kayit/model-calls?limit=200")
    return sorted((r for r in body["rows"] if r["id"] > after), key=lambda r: r["id"]) if status == 200 else []


def busy_model() -> None:
    """#306: the bridge allows 2 calls at the same time (the stub answers 429 to a third). Two people ask at the same
    moment, each with the search that the page sends too, and the assistant writes a note: everybody gets an answer."""
    last = model_calls()[-1]["id"]
    question = "Yıllık izin talebi kaç gün önce yapılır?"
    search = f"v1/search?q={urllib.parse.quote(question)}&k=8"
    calls = {
        "ayse asks": lambda: settle("ayse", {"question": question}),
        "misafir asks": lambda: settle("misafir", {"question": question}),
        "ayse searches": lambda: jcall("GET", f"api/k/ayse/{search}"),
        "misafir searches": lambda: jcall("GET", f"api/k/misafir/{search}"),
        "asistan writes a note": lambda: jcall("POST", "api/k/asistan/v1/notes", {
            "kind": "finding", "text": "CI notu: model yoğunken yazılan not."})}
    got = {}
    threads = [threading.Thread(target=lambda name=name, call=call: got.update({name: call()}))
               for name, call in calls.items()]
    for t in threads:
        t.start()
    seen = []
    while any(t.is_alive() for t in threads):
        seen.append(jcall("GET", "api/sira")[1])
        time.sleep(0.05)
    for name in ("ayse asks", "misafir asks"):
        ok(f"busy: {name} and gets an answer", got[name][0] == 200 and got[name][1].get("status") == "answered", got[name])
    for name in ("ayse searches", "misafir searches"):
        ok(f"busy: {name} and every stage works", got[name][0] == 200 and got[name][1]["results"]
           and "failed" not in got[name][1].get("retrieval", {}).values(), got[name])
    ok("busy: asistan writes a note", got["asistan writes a note"][0] == 201, got["asistan writes a note"])
    ok("busy: the page could see the queue", any(s["waiting"] for s in seen) and all(s["running"] <= 2 for s in seen), seen)
    ok("busy: the queue is empty at the end", jcall("GET", "api/sira") == (200, {"running": 0, "waiting": 0}))
    rows = model_calls(last)
    ok("busy: never more than 2 calls at the same time", rows and all(r["http_status"] == 200 for r in rows), rows)
    ok("busy: one question makes one model answer", sum(r["route"] == "chat-ajan" for r in rows) == 2, rows)

    for word, first in (("KÖPRÜ-YOĞUN", 429), ("KÖPRÜ-KOPUK", None)):
        last = model_calls()[-1]["id"]
        status, result = settle("ayse", {"question": f"{word}: {question}"})
        chats = [r["http_status"] for r in model_calls(last) if r["route"] == "chat-ajan"]
        ok(f"busy: the answer comes after a first call with {first or 'no answer'}", status == 200
           and result.get("status") == "answered" and chats == [first, 200], (status, result, chats))


def check() -> None:
    saw_503 = ready_wait(True)
    ok("saglik: 503 while core seeds, then 200", saw_503, "never saw 503 before 200")

    status, durum = jcall("GET", "api/durum")
    ready = durum.get("ready", {}) if isinstance(durum, dict) else {}
    ok("durum: seed facts and core health", status == 200 and sorted(b["slug"] for b in ready.get("books", [])) == ALL_BOOKS
       and durum["core"]["ok"] and str(ready.get("core_version", "")).startswith("v") and ready.get("next_reset"),
       durum)

    # --- persona isolation -------------------------------------------------------------------------------------
    books = {}
    for persona in ("ayse", "misafir", "asistan", "kurator"):
        status, body = jcall("GET", f"api/k/{persona}/v1/books")
        books[persona] = sorted(b["book"] for b in body["books"]) if status == 200 else status
    ok("books: ayse sees every book", books["ayse"] == ALL_BOOKS, books["ayse"])
    ok("books: misafir sees only the public book", books["misafir"] == [GUEST_BOOK], books["misafir"])
    ok("books: asistan (delegation) and kurator see every book", books["asistan"] == ALL_BOOKS == books["kurator"], books)
    status, who = jcall("GET", "api/k/asistan/v1/whoami")
    ok("whoami: asistan is an agent for ayse", who == {"principal": "agent:demo-asistan", "on_behalf_of": "user:ayse.yilmaz"}, who)

    query = urllib.parse.quote("yıllık izin")
    status, found = jcall("GET", f"api/k/ayse/v1/search?q={query}&book=ik-el-kitabi&k=3")
    ok("search: ayse finds the HR leave policy", status == 200 and found["results"], (status, found))
    handle = found["results"][0]["citation"]
    ok("citation: ayse opens an ik-el-kitabi passage",
       jcall("GET", "api/k/ayse/v1/citation?handle=" + urllib.parse.quote(handle))[0] == 200)
    status, body = jcall("GET", "api/k/misafir/v1/citation?handle=" + urllib.parse.quote(handle))
    ok("citation: misafir gets 403 on the same ik-el-kitabi handle", status == 403, (status, body))
    status, found = jcall("GET", f"api/k/misafir/v1/search?q={query}&k=8")
    ok("search: misafir gets no ik-el-kitabi passage",
       status == 200 and all(r["citation"].startswith(f"{GUEST_BOOK}@") for r in found["results"]), found)

    status, files = jcall("GET", "api/k/ayse/v1/books/ik-el-kitabi/files")
    paths = [f["path"] for f in files["files"]]
    ok("files: ayse lists the HR files; the erased letter is not current",
       status == 200 and "izin-politikasi.md" in paths and "ayrilan-calisan-mektubu.md" not in paths, paths)
    cid = files["content_id"]
    ok("files: ayse reads izin-politikasi.md", call("GET", f"api/k/ayse/v1/files/ik-el-kitabi/{cid}/izin-politikasi.md")[0] == 200)
    ok("files: misafir gets 403", call("GET", f"api/k/misafir/v1/files/ik-el-kitabi/{cid}/izin-politikasi.md")[0] == 403)

    # the salary file has ai_input n: a person reads it, an agent gets text null
    status, found = jcall("GET", "api/k/asistan/v1/search?q=" + urllib.parse.quote("maaş bantları") + "&book=ik-el-kitabi&k=8")
    salary = [r for r in found["results"] if "maas-bantlari.md" in r["citation"]]
    ok("rights: the agent gets text null for maas-bantlari.md (ai_input n)",
       salary and salary[0]["text"] is None and "AI input" in str(salary[0].get("withheld")), salary)
    status, found = jcall("GET", "api/k/ayse/v1/search?q=" + urllib.parse.quote("maaş bantları") + "&book=ik-el-kitabi&k=8")
    ok("rights: the person gets the text of maas-bantlari.md",
       any("maas-bantlari.md" in r["citation"] and r["text"] for r in found["results"]), found)

    # --- erasure --------------------------------------------------------------------------------------------------
    status, erasures = jcall("GET", "api/kayit/silmeler")
    ok("silmeler: chain ok, signatures checked with the installation key",
       status == 200 and erasures["chain"]["ok"] and erasures["chain"]["signatures"] == "checked"
       and erasures["records"] and all(r["check"].values() for r in erasures["records"]), erasures.get("chain"))
    gone = erasures["erased_files"][0]
    status, body = jcall("GET", f"api/k/ayse/v1/files/{gone['book']}/{gone['content_id']}/{gone['path']}")
    ok("files: the erased file is refused (404 erased)", status == 404 and "erased" in str(body), (status, body))

    # --- notes ----------------------------------------------------------------------------------------------------
    status, notes = jcall("GET", "api/k/ayse/v1/notes?book=ajan-defteri&sets=current&sets=open")
    kinds = sorted((i["standing"], i["acceptance"]["kind"]) for i in notes["items"])
    ok("notes: one pending and one accepted with a recorded statement (operator_cli)",
       ("approved", "operator_cli") in kinds and ("pending", "none") in kinds, kinds)
    status, receipt = jcall("POST", "api/k/asistan/v1/notes", {"kind": "lesson", "text": "CI notu: asistan canlı not önerisi."})
    ok("notes: asistan proposes a note (201, model, pending)",
       status == 201 and receipt["origin"] == "model" and receipt["standing"] == "pending", (status, receipt))
    ok("notes: POST as ayse is 403", call("POST", "api/k/ayse/v1/notes", {"kind": "lesson", "text": "x"})[0] == 403)
    ok("proxy: a disallowed GET is 403", call("GET", "api/k/ayse/v1/admin/x")[0] == 403)
    ok("proxy: a disallowed POST is 403", call("POST", "api/k/ayse/v1/packages", {})[0] == 403)
    ok("proxy: an unknown persona is 404", call("GET", "api/k/nobody/v1/books")[0] == 404)

    # --- ask ------------------------------------------------------------------------------------------------------
    result = ask("ayse", "Yıllık izin talebi kaç gün önce yapılır?")
    ok("ask ayse: the citation opens", call("GET", "api/k/ayse/v1/citation?handle="
                                            + urllib.parse.quote(result["evidence"][0]["citation"]))[0] == 200)
    sample_questions()
    guest_isolation()
    busy_model()

    # --- records, package story, MCP, feed --------------------------------------------------------------------------
    status, calls = jcall("GET", "api/kayit/model-calls?limit=5")
    ok("model-calls: rows from model_call", status == 200 and calls["rows"] and calls["rows"][0]["route"], calls)
    status, story = jcall("GET", "api/hikaye/paket")
    ok("paket: the sample package is published", status == 200 and story["import"]["status"] == "published"
       and story["trusted_key"] and story["use_policies"], story)
    status, mcp = jcall("GET", "api/mcp/araclar")
    ok("mcp: 19 tools", status == 200 and len(mcp["tools"]) == 19, (status, str(mcp)[:200]))
    status, feed = call("GET", "api/k/ayse/v1/feed")
    text = feed.decode("utf-8", "replace")
    ok("feed: 200 Atom with at least one entry", status == 200 and "<feed" in text and "<entry" in text, (status, text[:200]))


def web_restart() -> None:
    """A web server that starts on a seeded stack reads the open ask jobs from the database (role vitrin_okur) before
    it lets a model call through. The log line of that read is checked by the caller."""
    ready_wait(False)
    deadline, status, found = time.time() + 30, 0, None
    path = "api/k/ayse/v1/search?q=" + urllib.parse.quote("yıllık izin") + "&book=ik-el-kitabi&k=3"
    while time.time() < deadline:
        status, found = jcall("GET", path)
        if status != 503:
            break
        time.sleep(1)
    ok("web restart: search answers after the open jobs are read", status == 200 and found["results"], (status, found))


def reset() -> None:
    ready_wait(False)
    status, before = jcall("GET", "api/durum")
    first = before["ready"]["seed_at"]
    ok("reset: stack is up with its first seed", status == 200, before)
    deadline = time.time() + 240
    saw_503, second = False, first
    while time.time() < deadline and second == first:
        status, _ = call("GET", "saglik", timeout=5)
        saw_503 = saw_503 or status != 200
        if status == 200:
            second = jcall("GET", "api/durum")[1].get("ready", {}).get("seed_at", first)
        time.sleep(1)
    ok("reset: core left at the reset time and seeded again (new seed_at)", second != first, (first, second))
    ok("reset: saglik was not ready during the reseed", saw_503, "saglik stayed 200")
    ready_wait(False)
    status, body = jcall("GET", "api/k/ayse/v1/books")
    ok("reset: web uses the new tokens without a restart (ayse sees every book)",
       status == 200 and sorted(b["book"] for b in body["books"]) == ALL_BOOKS, (status, body))
    guest = [b["book"] for b in jcall("GET", "api/k/misafir/v1/books")[1]["books"]]
    ok("reset: misafir still sees only the public book", guest == [GUEST_BOOK], guest)
    status, notes = jcall("GET", "api/k/ayse/v1/notes?book=ajan-defteri&sets=current&sets=open")
    ok("reset: the notes of visitors are gone (2 seed notes)", status == 200 and len(notes["items"]) == 2, notes)


if __name__ == "__main__":
    started = time.time()
    try:
        {"check": check, "web-restart": web_restart, "reset": reset}[sys.argv[1]]()
    except (Failed, KeyError, IndexError, TypeError) as exc:
        print(exc if isinstance(exc, Failed) else f"FAIL unexpected {type(exc).__name__}: {exc}")
        sys.exit(1)
    print(f"{PASSED} checks passed in {time.time() - started:.1f} s")
