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
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("DEMO_URL", "http://127.0.0.1:18080/poc/kutuphane/")
READY_TIMEOUT = int(os.environ.get("DEMO_READY_TIMEOUT", "300"))
ALL_BOOKS = ["ajan-defteri", "ik-el-kitabi", "sirket-el-kitabi", "tedarikci-paketi", "teknik-notlar"]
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


def ask(persona: str, question: str) -> dict:
    status, started = jcall("POST", f"api/k/{persona}/v1/ask", {"question": question})
    ok(f"ask {persona}: background job queued", status == 202 and "job_id" in started, (status, started))
    for _ in range(60):
        status, job = jcall("GET", f"api/k/{persona}/v1/jobs/{started['job_id']}")
        if job["status"] not in ("queued", "running"):
            break
        time.sleep(1)
    ok(f"ask {persona}: job succeeded", job["status"] == "succeeded", job)
    status, result = jcall("GET", f"api/k/{persona}/v1/jobs/{started['job_id']}/result")
    ok(f"ask {persona}: result answered with a citation",
       status == 200 and result["status"] == "answered" and result["body"] and result["evidence"], (status, result))
    return result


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
    ok("books: ayse sees 5", books["ayse"] == ALL_BOOKS, books["ayse"])
    ok("books: misafir sees only sirket-el-kitabi", books["misafir"] == ["sirket-el-kitabi"], books["misafir"])
    ok("books: asistan (delegation) and kurator see 5", books["asistan"] == ALL_BOOKS == books["kurator"], books)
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
       status == 200 and all(r["citation"].startswith("sirket-el-kitabi@") for r in found["results"]), found)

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
    ask("misafir", "Uzaktan çalışma kuralları nelerdir?")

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
    ok("reset: web uses the new tokens without a restart (ayse sees 5 books)",
       status == 200 and len(body["books"]) == 5, (status, body))
    ok("reset: misafir still sees 1 book", len(jcall("GET", "api/k/misafir/v1/books")[1]["books"]) == 1)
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
