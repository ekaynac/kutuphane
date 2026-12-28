# Kütüphane showcase demo

This folder is the package for the Mega PoC showcase (runner contract v4). It runs Kütüphane v1.2.0 with sample data
of a made-up company, "Örnek Lojistik A.Ş.". No product code changes: everything is in `demo/`.

All names, numbers and documents are made up. There is no real person, customer or Spark data.

## What runs

| Service | Image | Job |
|---|---|---|
| `db` | built from `pgvector/pgvector:0.8.0-pg17` | Postgres. Data is in a tmpfs (the contract has no volume). |
| `core` | `core/Dockerfile`, from `ghcr.io/ekaynac/kutuphane:v1.2.0` | Kütüphane Core. It seeds itself. Port 8080 is the API, port 8081 serves the seed files. |
| `web` | `web/Dockerfile` | The showcase page and its proxy. This is the only public service (port 8080, under `DEMO_TABAN`). |

Contract v3 has a read-only root file system and no volume, so `core` and `web` cannot share files. `core` serves its
seed files over HTTP on the private network: `GET http://core:8081/<name>` for `hazir.json`, `ayse.jwt`,
`misafir.jwt`, `asistan.jwt`, `kurator.jwt`, `vitrin_okur.dsn` (the read-only database address) and
`kurulum_anahtari.pub.pem` (the public key of the erasure records). A file that does not exist gives 404. Nothing is
published: port 8081 is only for the services of this project. `web` reads the base address from `CEKIRDEK_DOSYA_URL`.

`db` uses trust authentication. This is safe here only because the database has no published port and lives on the
private network of this project. Do not copy this setting to a real install.

## Personas

| Persona | Principal | What it can read |
|---|---|---|
| `ayse` | `user:ayse.yilmaz` (HR specialist) | `tanitim`, `sirket-el-kitabi`, `ik-el-kitabi`, `teknik-notlar`, `tedarikci-paketi`, `ajan-defteri` |
| `misafir` | `user:misafir` (guest) | `tanitim` only |
| `asistan` | `agent:demo-asistan`, acting for `ayse` | The same books as `ayse`, through a delegation. It may propose notes to `ajan-defteri`. |
| `kurator` | `user:demo.kurator` | Curator of every book. |

The guest reads public content only: every internal rule is in `sirket-el-kitabi`, for staff (#305). Do not give the
guest a second book, and do not put an internal rule in `tanitim`: `deploy/demo_ci/e2e.py` tries every read route as
the guest and names the files that the guest may see. A visitor of the showcase can still choose the persona `ayse`;
that is its purpose. The record screens show book names to every visitor, and never the text of a document.

The first sample question has an answer for both personas. The answers of the others are only in staff books, so they
show the difference between `ayse` and `misafir`. The file
`ik-el-kitabi/maas-bantlari.md` has `ai_input: n`: a person reads it, an agent gets `text: null`, and an answer never
uses it.

## Sample data (`veri/`)

| Folder | Content |
|---|---|
| `tanitim` | 3 public files: the company, its services, contact and visits. |
| `sirket-el-kitabi` | 6 files for staff: the introduction and 5 internal policies. |
| `ik-el-kitabi` | 5 HR files. One has `ai_input: n` (salary bands). One is a made-up personal-data card. |
| `_ik-v1` | The first version of `ik-el-kitabi` had one more file, a made-up reference letter. The seed erases it by law (see below). |
| `teknik-notlar` | 4 runbooks. One is `origin: assisted`, one is `origin: model`. |
| `tedarikci-paketi` | 3 files of a made-up supplier. They arrive as a signed package. |

Each folder has a `kstd.yaml` (kstd/0.3 format). Do not edit it by hand. After you change a sample file, run
`python3 demo/core/kstd_yaz.py`. The seed runs `kutuphane kstd-check` on every folder and stops when a digest is old.

## The seed (`core/baslat.py`)

`core` seeds itself at every start. The files are in a tmpfs, so a restart (also after a crash) loses them. The seed
takes about 15 to 25 seconds with a model stub. With a real model bridge it takes longer because it embeds about 70 passages in 17 calls.

| Step | Command (Kütüphane v1.2.0) |
|---|---|
| Reset | `DROP DATABASE kutuphane WITH (FORCE)`, `CREATE DATABASE`, create the roles `kutuphane_app` and `vitrin_okur` |
| Schema | `kutuphane migrate`; `core/db-roles.sql` (a copy of `deploy/db-roles.sql`); `core/vitrin-okur.sql` |
| Keys | `kutuphane dev-keys` (token issuer), `kutuphane keygen` twice (installation key, supplier key) |
| Tokens | `devauth.make_token` with a 36 hour life (the `dev-token` command lives 8 hours) |
| Grants | `kutuphane grant` (`curate`, `read`, `propose`) |
| Books | `kutuphane kstd-check`, then `kutuphane ingest` (it embeds the passages through the bridge) |
| Erasure | `kutuphane ingest` of version 2 without the letter; `erase plan`, `erase run --basis kvkk_m7 --append-to`, `erase verify` |
| Journal | `kutuphane agent add demo-asistan --shared ajan-defteri --curator user:demo.kurator`; `kutuphane delegate` |
| Package | `kutuphane pack`, `kutuphane trust`, `kutuphane use-policy add --unattended`; `POST /v1/packages` as `kurator`; `kutuphane imports publish-admitted` |
| Notes | `POST /v1/notes` as `asistan` (two notes); `kutuphane note standing <ref> approved --curator user:demo.kurator --reason …` for one |
| Ready | write the token files and `kurulum_anahtari.pub.pem`, then `hazir.json` last |

The package is published by an unattended use policy (acceptance kind `policy`). The accepted note has acceptance
kind `operator_cli` with a recorded reason. This is a recorded statement of the operator, not a passkey proof: the
curator web needs HTTPS and a passkey, and the showcase is plain HTTP. The visitor sees the human acceptance as a
recorded example.

`hazir.json` has `seed_at`, `next_reset`, `core_version`, `import_id`, `books` and `seed_seconds`.

## Nightly reset

At 03:00 Europe/Istanbul (at least 6 hours after the seed) `core` removes `hazir.json`, stops uvicorn and exits with
code 0. The database is dropped and made again by the next seed. The service has `restart: unless-stopped`, so Docker starts it again and the seed runs again. During the
seed `{DEMO_TABAN}saglik` answers 503. Notes that visitors proposed are gone after the reset.

## Model bridge

`core` reads `LLMDAP_URL` and `KUTUPHANE_LLMDAP_KEY` from the runner. It maps `LLMDAP_URL` to
`KUTUPHANE_LLMDAP_URL`. The routes and pinned models are in `compose.yml` (`chat-ajan`, `emb`, `rerank-gpu`;
`nvidia/Qwen3.8-Flash-Next-NVFP4`, `BAAI/bge-m3`, `BAAI/bge-reranker-v2-m3`). They must be the names of the routes of
the LLMDAP subject `poc-kutuphane`; the subject has only these three, and the bridge refuses any other route with
HTTP 403. If a name is not the same on the bridge, change it in `compose.yml`. The CI stub
(`deploy/demo_ci/bridge_stub.py`) accepts the same three routes.

The seed first makes one small embedding call. A wrong key or a bridge that is down gives one clear `HATA` line in
less than a second (for example `the model bridge refused the key (HTTP 403)`), and the seed stops.

Without `KUTUPHANE_LLMDAP_KEY` the seed does not start. The log says `HATA: the demo cannot seed: set …`, there is no
`hazir.json`, and `saglik` stays 503. The container waits 5 minutes and exits, and Docker starts it again.

## Run it locally

You need Docker with Compose v2 and a model bridge (LLMDAP, or a stub that serves `/bridge/<route>/v1/…`).

```sh
export LLMDAP_URL=http://<bridge>:8787 KUTUPHANE_LLMDAP_KEY=<key>
docker compose -p kutdemo -f demo/compose.yml -f <your-override.yml> up -d --build
docker compose -p kutdemo -f demo/compose.yml logs -f core     # wait for "seed done"
```

`compose.yml` has no `ports`. For a local test, put the port in an override file that you keep outside `demo/`:

```yaml
services:
  web:
    ports: ["127.0.0.1:18080:8080"]
```

The runner makes the root file system read-only and mounts a tmpfs at `/tmp` for every service. To test the same,
add `tmpfs: [/tmp]` to each service in your override file. Stop with `docker compose -p kutdemo -f demo/compose.yml down`.

Check the contract before you commit: `python3 ~/paylasim/mega-poc/sozlesme.py demo/` must exit with 0.

## Test setting

`DEMO_RESET_IN_SECONDS` (not set in `compose.yml`) makes the reset happen that many seconds after the seed. Use it in an
override file to test the nightly exit.

## Limits

The runner gives the whole demo 2 GB of memory (no swap) and 1 CPU. A tmpfs counts against the memory of its
service. `compose.yml` sets 512 MB for `db` (the data is about 40 MB), 768 MB for `core` and 256 MB for `web`: 1536 MB
in total. Measured peak with the stub: `core` 147 MB, `db` 102 MB (the data included). The visitors
share one agent, so `KUTUPHANE_NOTE_WRITES_PER_DAY` is 100.

At run time the demo has no internet. Only the model bridge is open.
