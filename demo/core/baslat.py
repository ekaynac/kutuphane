#!/usr/bin/env python3
"""Entrypoint of the demo `core` service (Kütüphane v1.2.1 with sample data).

What it does, in order:
1. Seed (first start, or after the nightly reset): reset the demo database, migrate, give the database roles their
   rights, ingest the sample books, set grants and the delegation, make a supplier package and publish it, erase one
   document by law, let an agent propose notes and a curator accept one, write the token files.
2. Write `hazir.json` (in the folder that port 8081 serves) as the LAST step. The `web` service treats a missing file as "not ready".
3. Serve with uvicorn (the same command as the image CMD).
4. At 03:00 Europe/Istanbul (at least 6 hours after the seed) stop uvicorn and exit 0. `restart: unless-stopped`
   starts the container again, and step 1 runs again.

Every start seeds again: the root file system is read-only (runner contract), so `/tmp` (a tmpfs) is empty after
a restart. The files for the `web` service (tokens, `hazir.json`) are served over HTTP on port 8081 of the private
network, because there is no volume that the two services can share.

The demo database uses trust authentication on the private compose network. The product is not changed: every step
is a `kutuphane` command of v1.2.1, an HTTP call to Core, or one SQL file.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from typing import NoReturn

import psycopg

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/Istanbul")
except Exception:  # no tz database in the image: Istanbul has been UTC+3 all year since 2016
    TZ = timezone(timedelta(hours=3))

DB_HOST = os.environ.get("DEMO_DB_HOST", "db")
OWNER_DSN = f"postgresql://kutuphane@{DB_HOST}:5432/kutuphane"       # the database owner and superuser
ADMIN_DSN = f"postgresql://kutuphane@{DB_HOST}:5432/postgres"
APP_DSN = f"postgresql://kutuphane_app@{DB_HOST}:5432/kutuphane"      # what Core uses
READER_DSN = f"postgresql://vitrin_okur@{DB_HOST}:5432/kutuphane"     # read only, for the web service
CORE_URL = "http://127.0.0.1:8080"
PUBLIC_URL = "http://core:8080"   # the host name the web service uses; the MCP endpoint checks it
ISSUER = "https://kimlik.demo.invalid/kutuphane"
JETON = Path(os.environ.get("DEMO_JETON_DIR", "/tmp/jetonlar"))   # a tmpfs: the root file system is read-only
FILES_PORT = 8081
VERI = Path(os.environ.get("DEMO_VERI_DIR", "/veri"))
WORK = Path("/tmp/demo")
CORE_VERSION = "v" + version("kutuphane")
RESET_HOUR = 3                      # local time
MIN_UPTIME = timedelta(hours=6)     # a seed at 02:50 must not reset again ten minutes later
TOKEN_TTL = 36 * 3600               # longer than the longest time to the next reset (30 hours)

KURATOR, AYSE, MISAFIR, ASISTAN = "user:demo.kurator", "user:ayse.yilmaz", "user:misafir", "agent:demo-asistan"
BOOKS = {  # slug -> title
    "tanitim": "Şirket Tanıtımı",   # public: the only book that the guest reads
    "sirket-el-kitabi": "Şirket El Kitabı",
    "ik-el-kitabi": "İK El Kitabı",
    "teknik-notlar": "Teknik Notlar",
    "tedarikci-paketi": "Tedarikçi Paketi: Kuzey Paletleme",
}
AYSE_BOOKS = list(BOOKS)
POLICY = ["--sensitivity", "normal", "--egress", "local_only", "--protection", "standard"]
REQUIRED_ENV = ["LLMDAP_URL", "KUTUPHANE_LLMDAP_KEY", "KUTUPHANE_ANSWER_MODEL", "KUTUPHANE_EMBED_MODEL",
                "KUTUPHANE_RERANK_MODEL", "KUTUPHANE_LLMDAP_ROUTE", "KUTUPHANE_LLMDAP_EMBED_ROUTE",
                "KUTUPHANE_LLMDAP_RERANK_ROUTE"]


class Hata(RuntimeError):
    """A seed step failed. The message is safe to log (no secret, no content)."""


def log(text: str) -> None:
    print(f"[demo {datetime.now(timezone.utc):%H:%M:%S}] {text}", flush=True)


# --- settings and process helpers -------------------------------------------------------------------------------

def core_env() -> dict:
    """The environment of Core and of every `kutuphane` command. No owner credential, no signing key, no dev switch."""
    env = dict(os.environ)
    env.update({
        "KUTUPHANE_DSN": APP_DSN, "KUTUPHANE_PUBLIC_URL": PUBLIC_URL, "KUTUPHANE_OIDC_ISSUER": ISSUER,
        "KUTUPHANE_OIDC_AUDIENCE": "kutuphane", "KUTUPHANE_OIDC_JWKS": str(WORK / "anahtar" / "jwks.json"),
        "KUTUPHANE_LLMDAP_URL": os.environ["LLMDAP_URL"],
    })
    for name in ("KUTUPHANE_LLMDAP_ROUTE_CLASS", "KUTUPHANE_LLMDAP_EMBED_ROUTE_CLASS",
                 "KUTUPHANE_LLMDAP_RERANK_ROUTE_CLASS"):
        env.setdefault(name, "local")   # the bridge runs on our own hardware (G13: stated, never a code default)
    return env


def cli(*args: str, owner: bool = False, signing: bool = False, dev: bool = False, ok: tuple = (0,)) -> str:
    """One `kutuphane` command. Returns stdout. `owner`: with the owner credential (curator commands)."""
    env = core_env()
    if owner:
        env["KUTUPHANE_CURATOR_DSN"] = OWNER_DSN
    if signing:
        env["KUTUPHANE_SIGNING_KEY"] = str(WORK / "kurulum.pem")
    if dev:
        env["KUTUPHANE_DEV"] = "1"
    proc = subprocess.run(["kutuphane", *map(str, args)], env=env, capture_output=True, text=True)
    if proc.returncode not in ok:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-6:]
        raise Hata(f"kutuphane {' '.join(map(str, args[:2]))} stopped with exit {proc.returncode}: " + " | ".join(tail))
    return proc.stdout


def cli_json(*args: str, **kw):
    return json.loads(cli(*args, **kw))


def http(method: str, path: str, token: str, body=None, content_type: str = "application/json", ok=(200, 201)):
    data = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else None)
    request = urllib.request.Request(CORE_URL + path, data=data, method=method,
                                     headers={"authorization": f"Bearer {token}", "content-type": content_type})
    try:
        with urllib.request.urlopen(request, timeout=180) as resp:
            status, payload = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, payload = exc.code, exc.read()
    if status not in ok:
        raise Hata(f"{method} {path.split('?')[0]} gave HTTP {status}: {payload[:200].decode('utf-8', 'replace')}")
    return json.loads(payload)


def sql(dsn: str, text: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(text)


# --- time ---------------------------------------------------------------------------------------------------------

def next_reset(now: datetime) -> datetime:
    """The first RESET_HOUR o'clock (Istanbul) that is more than MIN_UPTIME away. `DEMO_RESET_IN_SECONDS` is a test
    setting: the reset is that many seconds after the seed."""
    if os.environ.get("DEMO_RESET_IN_SECONDS"):
        return now + timedelta(seconds=int(os.environ["DEMO_RESET_IN_SECONDS"]))
    local = now.astimezone(TZ)
    moment = local.replace(hour=RESET_HOUR, minute=0, second=0, microsecond=0)
    while moment <= local + MIN_UPTIME:
        moment += timedelta(days=1)
    return moment.astimezone(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


# --- the seed -----------------------------------------------------------------------------------------------------

def step(title: str) -> None:
    log(f"seed: {title}")


def check_bridge() -> None:
    """One tiny embedding call before any work. A wrong key or a bridge that is down shows here in seconds, as one
    clear line, instead of after the retries of the first `ingest` (about 50 seconds)."""
    step("check the model bridge")
    request = urllib.request.Request(
        f"{os.environ['LLMDAP_URL'].rstrip('/')}/bridge/{os.environ['KUTUPHANE_LLMDAP_EMBED_ROUTE']}/v1/embeddings",
        data=json.dumps({"model": os.environ["KUTUPHANE_EMBED_MODEL"], "input": ["ping"]}).encode(), method="POST",
        headers={"content-type": "application/json", "authorization": f"Bearer {os.environ['KUTUPHANE_LLMDAP_KEY']}",
                 "x-llmdap-purpose": "health", "x-llmdap-for-subject": KURATOR,
                 "x-llmdap-correlation-id": "demo-preflight-" + str(int(time.time()))})
    try:
        urllib.request.urlopen(request, timeout=15).close()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise Hata(f"the model bridge refused the key (HTTP {exc.code}): check KUTUPHANE_LLMDAP_KEY and the "
                       "policy of the subject poc-kutuphane for the embeddings route") from None
        log(f"warning: the bridge answered the check with HTTP {exc.code}; the seed goes on")
    except OSError as exc:
        raise Hata(f"the model bridge is not reachable ({type(exc).__name__}): check LLMDAP_URL") from None


def reset_database() -> None:
    step("reset database and roles")
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS kutuphane WITH (FORCE)")
        conn.execute("CREATE DATABASE kutuphane")
        for role in ("kutuphane_app", "vitrin_okur"):
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                conn.execute(f"CREATE ROLE {role} LOGIN")   # trust authentication on the private network: no password


def migrate_and_grant() -> None:
    step("migrate, role rights")
    cli("migrate", owner=True)
    here = Path(__file__).parent
    sql(OWNER_DSN, (here / "db-roles.sql").read_text(encoding="utf-8"))      # unchanged copy of deploy/db-roles.sql
    sql(OWNER_DSN, (here / "vitrin-okur.sql").read_text(encoding="utf-8"))


def make_keys() -> dict:
    step("keys: token issuer, installation key, supplier key")
    cli("dev-keys", WORK / "anahtar", dev=True)
    cli("keygen", WORK / "kurulum.pem")
    return cli_json("keygen", WORK / "tedarikci.pem")


def mint_tokens() -> dict:
    """Dev-issued bearer tokens. The product tool `dev-token` lives 8 hours; the demo needs 36, so the same function
    runs here with a longer lifetime."""
    os.environ["KUTUPHANE_DEV"] = "1"
    try:
        from kutuphane import devauth
        devauth.TTL_SECONDS = TOKEN_TTL
        key = WORK / "anahtar" / "dev-private.pem"
        make = lambda **kw: devauth.make_token(key, issuer=ISSUER, audience="kutuphane", **kw)  # noqa: E731
        return {"ayse": make(sub="ayse.yilmaz"), "misafir": make(sub="misafir"), "kurator": make(sub="demo.kurator"),
                "asistan": make(sub="ayse.yilmaz", act="demo-asistan")}
    finally:
        del os.environ["KUTUPHANE_DEV"]


def set_grants() -> None:
    step("grants")
    for book in BOOKS:
        cli("grant", f"book:{book}", "curate", KURATOR, owner=True)
        cli("grant", f"book:{book}", "read", KURATOR)
    for book in AYSE_BOOKS:
        cli("grant", f"book:{book}", "read", AYSE)
    cli("grant", "book:tanitim", "read", MISAFIR)   # never a book with internal rules (#305)
    cli("grant", "book:tedarikci-paketi", "propose", KURATOR)   # the curator submits the sample package over HTTP


def check_and_ingest() -> None:
    step("kstd-check and ingest of the books (this embeds every passage)")
    work = WORK / "kitaplar"
    work.mkdir(parents=True)
    v1 = work / "ik-v1"
    shutil.copytree(VERI / "ik-el-kitabi", v1)
    shutil.copy2(VERI / "_ik-v1" / "ayrilan-calisan-mektubu.md", v1)
    shutil.copy2(VERI / "_ik-v1" / "kstd.yaml", v1 / "kstd.yaml")   # lists the erasable file too
    for folder in (VERI / "tanitim", VERI / "sirket-el-kitabi", v1, VERI / "ik-el-kitabi", VERI / "teknik-notlar",
                   VERI / "tedarikci-paketi"):
        out = cli("kstd-check", folder, ok=(0, 1))
        if "kstd L0: PASS" not in out:
            raise Hata(f"kstd-check failed for {folder.name}: run demo/core/kstd_yaz.py. {out.strip()[-300:]}")
    for slug, folder in (("tanitim", VERI / "tanitim"), ("sirket-el-kitabi", VERI / "sirket-el-kitabi"),
                         ("ik-el-kitabi", v1), ("ik-el-kitabi", VERI / "ik-el-kitabi"),
                         ("teknik-notlar", VERI / "teknik-notlar")):
        cli("ingest", folder, "--book", slug, "--title", BOOKS[slug], "--by", KURATOR, *POLICY, owner=True)


def erase_one_file() -> None:
    step("legal erasure of one document (erase plan, run, verify)")
    import hashlib
    digest = hashlib.sha256((VERI / "_ik-v1" / "ayrilan-calisan-mektubu.md").read_bytes()).hexdigest()
    scope = ["--by", KURATOR, "--digest", digest]
    plan = cli_json("erase", "plan", *scope, owner=True)
    cli("erase", "run", *scope, "--plan", plan["plan_digest"], "--basis", "kvkk_m7", "--request-ref", "TALEP-2026-014",
        "--append-to", WORK / "silmeler.jsonl", owner=True, signing=True)
    result = cli_json("erase", "verify", owner=True, signing=True)
    if not result.get("ok"):
        raise Hata(f"erase verify is not ok: {result}")


def make_journal_and_delegation() -> None:
    step("journal, agent, delegation")
    cli("agent", "add", "demo-asistan", "--shared", "ajan-defteri", "--curator", KURATOR, owner=True)
    cli("grant", "book:ajan-defteri", "read", AYSE)
    cli("grant", "book:ajan-defteri", "propose", AYSE)
    for book, mode in [(b, "read") for b in AYSE_BOOKS] + [("ajan-defteri", "read"), ("ajan-defteri", "propose")]:
        cli("delegate", AYSE, ASISTAN, f"book:{book}", mode, "--hours", "40",
            "--purpose", "Demo: asistan, Ayşe adına çalışır")


def prepare_package(supplier: dict) -> Path:
    step("supplier package: pack, trust, use policy")
    package = WORK / "tedarikci-1.pkg"
    cli("pack", VERI / "tedarikci-paketi", "--book", "tedarikci-paketi", "--title", BOOKS["tedarikci-paketi"],
        "--key", WORK / "tedarikci.pem", "--out", package, "--sequence", "1", *POLICY)
    cli("trust", supplier["public_key"], "--fingerprint", supplier["fingerprint"],
        "--name", "Kuzey Paletleme Ltd. (kurgusal)", "--by", KURATOR)
    cli("use-policy", "add", "tedarikci-paketi", "--key", supplier["fingerprint"], "--unattended", *POLICY,
        "--by", KURATOR, owner=True)
    return package


def publish_package(package: Path, tokens: dict) -> int:
    step("supplier package: receive over HTTP as the curator, publish by use policy")
    received = http("POST", "/v1/packages", tokens["kurator"], package.read_bytes(), "application/x-tar")
    if received.get("status") not in ("received", "verified"):
        raise Hata(f"the package was not verified: {json.dumps(received)[:300]}")
    cli("imports", "publish-admitted", owner=True)
    with psycopg.connect(OWNER_DSN) as conn:
        row = conn.execute("SELECT id, status FROM package_import WHERE book = 'tedarikci-paketi' "
                           "ORDER BY id DESC LIMIT 1").fetchone()
    if not row or row[1] != "published":
        raise Hata(f"the package is not published (import {row})")
    return row[0]


def first_citation(token: str, query: str, book: str, path_suffix: str) -> str:
    """The handle of the first passage of a file, found by search (never made up)."""
    from urllib.parse import urlencode
    hits = http("GET", "/v1/search?" + urlencode({"q": query, "book": book, "k": 8}), token)["results"]
    for hit in hits:
        if hit["citation"].split("#")[0].endswith("/" + path_suffix):
            return hit["citation"]
    raise Hata(f"search found no passage of {path_suffix} for {query!r}")


def propose_notes(tokens: dict) -> None:
    step("agent proposes two notes; the curator accepts one with a recorded statement")
    izin = first_citation(tokens["ayse"], "yıllık izin talebi kaç gün önce yapılır", "ik-el-kitabi",
                          "izin-politikasi.md")
    harcirah = first_citation(tokens["ayse"], "harcama bildirimi kaç iş günü içinde yapılır", "sirket-el-kitabi",
                              "politika/harcirah.md")
    accepted = http("POST", "/v1/notes", tokens["asistan"], {
        "book": "ajan-defteri", "kind": "finding", "idempotency_key": "demo:tohum:izin-1", "citations": [izin],
        "text": "Yıllık izin talebi en az 5 iş günü önce İK portalından yapılır; 10 iş gününü aşan izinlerde süre "
                "15 gündür. Çalışanlar bunu sık soruyor."})
    http("POST", "/v1/notes", tokens["asistan"], {
        "book": "ajan-defteri", "kind": "lesson", "idempotency_key": "demo:tohum:harcirah-1", "citations": [harcirah],
        "text": "Harcama bildirimi 10 iş günü sınırını geçerse ödeme bir sonraki aya kayıyor. Harcırah sorularında "
                "bu uyarıyı da vermek gerekir."})
    cli("note", "standing", accepted["ref"], "approved", "--curator", KURATOR, "--reason",
        "Kurator beyani (kayıtlı örnek): not, İK El Kitabı'ndaki izin politikasıyla karşılaştırıldı ve doğru "
        "bulundu; kabul edildi.", owner=True)


def write_tokens(tokens: dict) -> None:
    for name, token in tokens.items():
        path = JETON / f"{name}.jwt"
        path.write_text(token + "\n")
        path.chmod(0o644)
    pub = JETON / "kurulum_anahtari.pub.pem"   # for the erasure screen: it checks the signatures of the records
    pub.write_bytes((WORK / "kurulum.pub.pem").read_bytes())
    pub.chmod(0o644)
    dsn = JETON / "vitrin_okur.dsn"
    dsn.write_text(READER_DSN + "\n")
    dsn.chmod(0o644)


def clear_jeton() -> None:
    JETON.mkdir(parents=True, exist_ok=True)
    (JETON / "hazir.json").unlink(missing_ok=True)   # first: the web service must see "not ready" during a reseed
    for path in JETON.iterdir():
        if path.is_file():
            path.unlink()


# --- server -------------------------------------------------------------------------------------------------------

def start_server() -> subprocess.Popen:
    log("starting uvicorn")
    child = subprocess.Popen(
        ["uvicorn", "--factory", "kutuphane.server:app_from_env", "--host", "0.0.0.0", "--port", "8080",
         "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"], env=core_env())
    for _ in range(120):
        if child.poll() is not None:
            raise Hata(f"uvicorn stopped at start with exit {child.returncode}")
        try:
            urllib.request.urlopen(CORE_URL + "/healthz", timeout=2).close()
            return child
        except OSError:
            time.sleep(1)
    child.terminate()
    raise Hata("uvicorn did not answer /healthz in 120 seconds")


def stop_server(child: subprocess.Popen) -> None:
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=20)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


# --- main ---------------------------------------------------------------------------------------------------------

class FileHandler(SimpleHTTPRequestHandler):
    """Serves the files of JETON (tokens, `hazir.json`) to the `web` service. The root file system is read-only and
    there is no shared volume (runner contract), so the files go over the private network. Not listed, not logged."""

    def __init__(self, *args, **kw):
        super().__init__(*args, directory=str(JETON), **kw)

    def list_directory(self, path):
        self.send_error(404)

    def log_message(self, *args):
        pass


def serve_files() -> None:
    JETON.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("0.0.0.0", FILES_PORT), FileHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def wait_for_database() -> None:
    for _ in range(120):
        try:
            psycopg.connect(ADMIN_DSN, connect_timeout=3).close()
            return
        except psycopg.Error:
            time.sleep(2)
    raise Hata("the database did not answer in 240 seconds")


def seed() -> tuple[dict, subprocess.Popen]:
    started = time.monotonic()
    clear_jeton()
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    now = datetime.now(timezone.utc)
    check_bridge()
    reset_database()
    migrate_and_grant()
    supplier = make_keys()
    tokens = mint_tokens()
    set_grants()
    check_and_ingest()
    erase_one_file()
    make_journal_and_delegation()
    package = prepare_package(supplier)
    server = start_server()
    try:
        import_id = publish_package(package, tokens)
        propose_notes(tokens)
        books = [{"slug": b["book"], "title": b["title"], "kind": b["kind"]}
                 for b in http("GET", "/v1/books", tokens["kurator"])["books"]]
    except BaseException:
        stop_server(server)
        raise
    write_tokens(tokens)
    seconds = round(time.monotonic() - started)
    ready = {"seed_at": iso(now), "next_reset": iso(next_reset(now)), "core_version": CORE_VERSION,
             "import_id": import_id, "books": books, "seed_seconds": seconds}
    tmp = JETON / "hazir.json.tmp"
    tmp.write_text(json.dumps(ready, ensure_ascii=False))
    tmp.chmod(0o644)
    tmp.rename(JETON / "hazir.json")   # last, and whole or not at all
    log(f"seed done in {seconds} seconds")
    return ready, server


def fail_and_exit(message: str, wait: int) -> NoReturn:
    log(f"HATA: {message}")
    (JETON / "hazir.json").unlink(missing_ok=True)
    time.sleep(wait)   # a pause, so that `restart` does not spin
    sys.exit(1)


def main() -> None:
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        fail_and_exit(f"the demo cannot seed: set {', '.join(missing)} (the model bridge URL and key are needed to "
                      "embed the sample books). The service stays not ready.", 300)
    child: subprocess.Popen | None = None
    stopping = False
    serve_files()   # first: until the seed has written `hazir.json`, the web service gets 404 and answers 503

    def on_term(*_):
        nonlocal stopping
        stopping = True
        if child is None:   # still seeding: nothing to stop in order, the next start seeds again
            (JETON / "hazir.json").unlink(missing_ok=True)
            sys.exit(0)
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    try:
        wait_for_database()
        ready, child = seed()
    except Exception as exc:
        if not isinstance(exc, Hata):
            traceback.print_exc()
        fail_and_exit(str(exc) if isinstance(exc, Hata) else f"{type(exc).__name__}: {exc}", 120)
    deadline = parse(ready["next_reset"])
    while not stopping:
        if child.poll() is not None:
            fail_and_exit(f"uvicorn stopped with exit {child.returncode}", 5)
        if datetime.now(timezone.utc) >= deadline:
            log("nightly reset: leaving so that the container restarts and seeds again")
            (JETON / "hazir.json").unlink(missing_ok=True)
            break
        time.sleep(2)
    stop_server(child)


if __name__ == "__main__":
    main()
