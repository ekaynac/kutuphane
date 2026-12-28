# Showcase web service

This service is the public part of the Kütüphane demo. It shows ten screens, and it is the only service that visitors reach.
It does not change the product: it only calls Core (v1.2.1) over HTTP and reads three views from the database.

## What it does

1. It serves a static single-page app (plain HTML, CSS and ES modules; no build step, no CDN).
2. It proxies a short list of Core routes. Each of four demo users has its own token. The token stays on the server.
3. It reads the database with a read-only role, for the model-call log, the erasure records and the package story.
4. It answers the health check.

Everything is under the path in `DEMO_TABAN` (for example `/poc/kutuphane/`). The gateway does not remove the prefix.

## Routes

`{T}` is `DEMO_TABAN` with a slash at the start and at the end.

| Route | What it gives |
|---|---|
| `GET {T}` | The app. `{T}static/` has the files (fonts, CSS, JS, `sorular.json`). |
| `GET {T}saglik` | `200` only when Core `/healthz` is `200` and `hazir.json` exists on the file server of Core. Else `503`. |
| `GET/POST {T}api/k/{persona}/v1/<path>` | Proxy to Core `/v1/<path>` with the bearer token of the persona. See the allow-list below. |
| `GET {T}api/kayit/model-calls?limit=N` | Rows of `model_call` (`N` from 1 to 200). |
| `GET {T}api/kayit/silmeler` | Erasure records, their items, a check of the chain (link, hash, id, signature), and the files that an erasure removed. |
| `GET {T}api/hikaye/paket[?id=N]` | The story of the sample package: import row, trusted key, use policy, publication, Core status. |
| `GET {T}api/mcp/araclar` | `tools/list` of Core `/mcp`, read with the `asistan` token. |
| `GET {T}api/durum` | `hazir.json`, Core health, server time. |
| `GET {T}api/sira` | `{"running", "waiting"}`: model calls that run now, and calls that wait for their turn. The page shows "model yoğun, sırada" from it. |

Personas: `ayse`, `misafir`, `asistan`, `kurator`. Any other name gives `404`.

### Allow-list of the proxy

Anything not listed gets `403`. The path is decoded once, and that one value is used for every decision and is the path sent to Core. A path with an encoded slash, a second layer of encoding (`%25…`), a control character, a backslash, or a `.`, `..` or empty segment gets `403`.

| Method | Core path | Note |
|---|---|---|
| GET | `books`, `books/{book}/files`, `files/{book}/{content_id}/{path}` | A file is sent as `text/plain` with `Content-Security-Policy: sandbox`. |
| GET | `search`, `citation`, `answers/{id}`, `jobs/{id}`, `jobs/{id}/result`, `feed`, `notes`, `notes/{book}/{nt_…}/neighbours`, `whoami` | |
| POST | `ask` | The body is rebuilt from `question` and `book`. The server sets `background: true`, so no call waits for a model, and its own `idempotency_key`. |
| POST | `jobs/{id}/cancel` | No body. |
| POST | `notes` | Only for persona `asistan`. The body is rebuilt from `kind`, `text` and `origin`. The server sets `book` to the journal. |

Limits: request body 16 KiB, query 4096 characters, Core response 4 MiB, Core call timeout 30 s (`search` and `notes`
have more, see the queue). `search` and `ask` share `ASK_PER_MINUTE` calls per minute. Visitors also share
`NOTES_PER_HOUR` notes per hour (the gateway hides client addresses). Other routes have no limit.

#### The queue for the model

The model bridge allows the demo 2 calls at the same time (#306). Core runs 1 `ask` job at a time
(`KUTUPHANE_JOB_WORKERS: 1` in `compose.yml`), and this server lets `MODEL_CONCURRENCY` (1) searches and notes through.
The model calls of one job, one search or one note run one after the other, so this makes 2. Change these numbers only
together with the limit of the bridge.

A call that finds no free place waits: at most `QUEUE_SIZE` calls, each for at most `QUEUE_SECONDS`, in the order in
which they came. When the queue is full or the wait ends, the answer is `429` with `Retry-After: 5`, and Core got no
call. At most `ASK_JOBS` `ask` jobs are open; the next `ask` waits in the same queue.

A search or a note keeps its place until Core answers. It has `MODEL_CALL_SECONDS`, the longest time that Core can use
the model for it, so an error shows only when Core has stopped to try. One exception: when the connection to Core itself
breaks before the reply (Core stopped, or the nightly reset), nobody can bring the answer any more, so the visitor gets
a `502` at once. The place then stays taken for `MODEL_CALL_SECONDS` more, because Core can still use the model.

A new server can not know if the last one left a search in Core. So it lets no search or note through for its first
`START_HOLD_SECONDS`, about 4 minutes (decision of Enes, 2026-12-28: never more calls than the bridge allows). Searches
that come in this time wait in the queue and get no error, up to `QUEUE_SIZE`; their `QUEUE_SECONDS` start when the
time ends. An `ask` does not wait: the page shows the answer at once, and the check of the sources that the model did
not get (a search) follows when it ends.

An `ask` job keeps its place until Core says that the job ended or is gone: a poll of the asking persona, or a check
that one thread makes every `JOB_CHECK_SECONDS`. A job that runs longer than `JOB_CANCEL_SECONDS` is cancelled and keeps
its place until it stops. When the reply of Core to an `ask` is lost, or is not a 4xx and has no job id, the place stays
taken: the check thread sends the same `ask` again (same key) to find the job, and cancels it. A restarted server first
reads the open `ask` jobs from the database (role `vitrin_okur`: `id`, `principal`, `on_behalf_of` and `status` of
`ask_job`, not the question) and keeps a place for each; until then `ask` answers `503`. When the seed file server
answers `404` for the DSN, the database is new and there is nothing to read.

The page sends a question once. Core tries a model call again when the bridge is busy for a moment (v1.2.1), inside the
same job.

## Seed files

The service has no volume and writes no file. It reads the seed files over HTTP from the file server of Core
(`CEKIRDEK_DOSYA_URL`, default `http://core:8081/`). The timeout is 2 s. A file is kept for 10 s, and the cache is dropped
when Core answers `401` or `503` or the database refuses the DSN, so the nightly reseed is picked up. A `404` or a
connection error means "not seeded": `saglik` and the API routes answer `503`. No seed file goes to the browser.

| File | Use |
|---|---|
| `ayse.jwt`, `misafir.jwt`, `asistan.jwt`, `kurator.jwt` | Bearer tokens. |
| `vitrin_okur.dsn` | libpq DSN of the read-only role. |
| `hazir.json` | Written last. `{"seed_at", "next_reset", "core_version", "import_id", "books"}`. |
| `kurulum_anahtari.pub.pem` | Optional. The public key of the installation. With it, the signatures of the erasure records are checked. Without it, the screen says "not checked". |

The root file system can be read-only: the image sets `PYTHONDONTWRITEBYTECODE=1` and the server writes nothing.

The role needs `SELECT` on `model_call`, `erasure`, `erasure_item`, `content_version`, `book`, `package_import` (without the
`package` column), `publication`, `trusted_key` and `use_policy`. `policy_version` is optional. A missing optional table
does not stop the package story.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `DEMO_TABAN` | `/` | Path prefix. |
| `PORT` | `8080` | Listen port. |
| `CORE_URL` | `http://core:8080` | Core base URL. |
| `CEKIRDEK_DOSYA_URL` | `http://core:8081/` | Base URL of the seed files. |
| `DOSYA_ONBELLEK_SN` | `10` | Seconds that a seed file is kept. |
| `PAKET_KITAP` | `tedarikci-paketi` | Book of the sample package. |
| `DEFTER` | `ajan-defteri` | Journal for the notes of the agent. |
| `ASK_PER_MINUTE`, `NOTES_PER_HOUR` | `20`, `30` | Shared limits (`ASK_PER_MINUTE` counts `search` and `ask` together). |
| `CORE_TIMEOUT` | `30` | Seconds to wait for a reply of Core, when the call does not wait for a model. |
| `MODEL_CALL_SECONDS` | `250` | The same for a search or a note. Core has 2 model calls of at most 120 s for a search. |
| `START_HOLD_SECONDS` | `MODEL_CALL_SECONDS` | A new server lets no search or note through for this time. A smaller value is only safe when the model answers faster (the CI test). |
| `MODEL_CONCURRENCY` | `1` | Searches and notes at the same time. |
| `ASK_JOBS` | `3` | Open `ask` jobs. Core refuses a fourth job of one persona. |
| `QUEUE_SIZE`, `QUEUE_SECONDS` | `8`, `30` | Calls that may wait for the model, and how long each one waits. |
| `JOB_CANCEL_SECONDS` | `300` | An `ask` job that runs longer is cancelled. |
| `JOB_CHECK_SECONDS` | `5` | How often the server asks Core about the `ask` jobs that hold a call. |

## Change the text

- The sample questions are in `static/sorular.json`. Keep them in line with the sample books, and with
  `SAMPLE_QUESTIONS` in `deploy/demo_ci/e2e.py` (the file with the answer to each question).
- The text of each screen is in `static/js/screens/`. The Turkish names of Core values are in `static/js/labels.js`.

## Local check

```sh
python3 -m py_compile server.py
docker build -t kutuphane-vitrin-web .
```

To try it, run the image on the network of the demo stack and publish the port on `127.0.0.1` with a throwaway override file. Do not commit that file.

## Fields to treat with care

Core v1.2.1 has no `purpose` or `route class` column in `model_call`. The screen shows what the table has: time, route,
model, caller, user acted for, source books, outcome. The feed route came in v1.2.0: with an older Core the screen
shows a "not in this Core version" state when Core answers `404`.
