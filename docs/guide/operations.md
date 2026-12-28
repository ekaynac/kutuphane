# Operations

This guide is for the operator. It shows how to run Kütüphane from the command line (`kutuphane`).
Concepts: [concepts.md](concepts.md). Installation: [install.md](install.md). Problems:
[troubleshooting.md](troubleshooting.md).

Every command prints JSON on stdout. Errors go to stderr.

| Exit code | Meaning |
|---|---|
| `0` | The command succeeded. |
| `1` | `index`: no embeddings route is set. `show`: no such book. `kstd-check`: the check failed or there is no `kstd.yaml`. |
| `2` | An error (bad input, policy error, database error), or `KUTUPHANE_CURATOR_DSN` is not set for a curator command (`ingest`, `approve-import` and `reject-import` too), or `--by` does not hold `curate` on the book. |
| `3` | `read`, `reopen`, `decisions export`, `journal export`, `note standing`, `note rollback`: access denied. `ingest`, `approve-import`, `index`: the version is live, but its index is incomplete. |
| `4` | `whoami`: the token is not valid. |
| `5` | `receive`: the package is not verified. |

## 1. Environment

### Database connections

`KUTUPHANE_DSN` is the app role `kutuphane_app`, which cannot write Standing. The server and every command use it,
except the curator commands. `KUTUPHANE_CURATOR_DSN` is the owner role, for `migrate` and the curator commands. Keep
it out of every environment that an agent can read; the `core` container gets only `KUTUPHANE_DSN`. Without it,
`migrate` uses `KUTUPHANE_DSN` (one-role development database only), and the curator commands stop with exit code 2:

```
error: KUTUPHANE_CURATOR_DSN is not set (the curator credential)
hint: it is the database owner role; in a compose install postgresql://kutuphane:<KUTUPHANE_DB_PASSWORD in .env>@127.0.0.1:55432/kutuphane (install.md, step 2). Type it; never store it where an agent can read it.
```

Create the app role once as the owner (`CREATE ROLE kutuphane_app LOGIN PASSWORD '…'`) and put its password in
`.env` as `KUTUPHANE_APP_DB_PASSWORD`. After every `migrate`, apply the grants as the owner. The server does not
start while the schema does not match the code.

```sh
kutuphane migrate
psql "$KUTUPHANE_CURATOR_DSN" -v ON_ERROR_STOP=1 -f deploy/db-roles.sql
```

### Variables

All `KUTUPHANE_*` variables of the code, the compose files (`compose.yaml`, `deploy/compose.full.yaml`) and
`deploy/`. "full" means full stack compose.

| Variable | Default | Effect |
|---|---|---|
| `KUTUPHANE_DSN` | compose: app role at `postgres:5432/kutuphane` | Database connection as the app role. Required. |
| `KUTUPHANE_CURATOR_DSN` | none | Owner connection: `migrate`, `note standing`, `note rollback`, `note expire`, `skill clear`. |
| `KUTUPHANE_EVIDENCE_EXPIRY_DAYS` | `90` | `note expire`: days without use (1–36500). `--days` wins. |
| `KUTUPHANE_DB_PASSWORD` | none (compose stops) | Password of the Postgres owner `kutuphane` in compose. |
| `KUTUPHANE_APP_DB_PASSWORD` | empty | Password of `kutuphane_app` in the compose `KUTUPHANE_DSN`. |
| `KUTUPHANE_PUBLIC_URL` | none | Public URL of the server. Required. |
| `KUTUPHANE_BIND` | `127.0.0.1` | Compose: host address of the ingress port `8080`. |
| `KUTUPHANE_UI_DIR` | none | Web UI files that the server serves. Optional. |
| `KUTUPHANE_OIDC_ISSUER` | none | IdP issuer, exactly as the tokens carry it. Required by the server and `whoami`. |
| `KUTUPHANE_OIDC_AUDIENCE` | `kutuphane` | Expected token audience. |
| `KUTUPHANE_OIDC_JWKS` | compose: `/run/kutuphane/jwks.json` | Path of the JWKS file. Required. |
| `KUTUPHANE_OIDC_JWKS_FILE` | `./deploy/jwks.json` | Compose: the host file mounted as the JWKS. |
| `KUTUPHANE_OIDC_ISSUERS` | none | JSON file of more issuers ([below](#more-than-one-token-issuer)). Set it for the CLI too: `grant … curate` reads it. |
| `KUTUPHANE_LLMDAP_URL` | compose: `http://llmdap:8787` | LLMDAP gateway. Without it: no model call, full-text search only, no answers ([light install](install.md#light-install)). |
| `KUTUPHANE_LLMDAP_KEY` | none | Core's LLMDAP subject key. |
| `KUTUPHANE_LLMDAP_ROUTE` | full: `chat` | Route for answers and question translation. |
| `KUTUPHANE_LLMDAP_ROUTE_CLASS` | compose: `local` | `local` or `cloud`. A `local_only` book never goes to a `cloud` route. |
| `KUTUPHANE_ANSWER_MODEL` | full: `nvidia/Qwen3.8-Flash-Next-NVFP4` | Answer model. Required by the server with `KUTUPHANE_LLMDAP_URL` or `KUTUPHANE_ANSWER_PROVIDER=openai`. `ask --model` sets it for the CLI. |
| `KUTUPHANE_ANSWER_PROVIDER` | `llmdap` | `llmdap` or `openai`: where answers and question translation go ([direct providers](#direct-model-providers)). |
| `KUTUPHANE_ANSWER_OPENAI_URL`, `_KEY`, `_CLASS` | none (compose: passed through, empty) | With provider `openai`, all three are required: the endpoint, the API key and the class (`local` or `cloud`, no default). |
| `KUTUPHANE_LLMDAP_EMBED_ROUTE` | full: `emb` | Embeddings route. Without it, search is full text only. |
| `KUTUPHANE_LLMDAP_EMBED_ROUTE_CLASS` | compose: `local` | Route class of the embeddings route. |
| `KUTUPHANE_EMBED_MODEL` | compose: `BAAI/bge-m3` | Pinned embedding model. With provider `openai`: the model name that the endpoint takes. |
| `KUTUPHANE_EMBED_PROVIDER` | `llmdap`; `compose.yaml`: `openai` | `llmdap` or `openai`: where embeddings go. With `openai`, the embedder is always on and needs `KUTUPHANE_EMBED_MODEL`. |
| `KUTUPHANE_EMBED_OPENAI_URL`, `_KEY`, `_CLASS` | none; `compose.yaml`: fixed `http://embedder:8000`, `not-a-secret`, `local` | With provider `openai`, all three are required, as for the answer model. In `compose.yaml` the three are one fixed set: your settings do not change them; `compose.nomodels.yaml` takes yours with no default ([standalone embedder](#standalone-embedder)). |
| `KUTUPHANE_LLMDAP_RERANK_ROUTE` | full: `rerank` | Rerank route; without it, no reranking. Local: `rerank` (CPU) or `rerank-gpu` ([install.md](install.md#gpu-reranker)). |
| `KUTUPHANE_LLMDAP_RERANK_ROUTE_CLASS` | compose: `local` | Route class of the rerank route. |
| `KUTUPHANE_RERANK_MODEL` | compose: `BAAI/bge-reranker-v2-m3` | Pinned rerank model. |
| `KUTUPHANE_RERANK_PROVIDER` | `llmdap`; `compose.yaml`: `openai` | `llmdap` or `openai`: where reranking goes. With `openai`, the reranker is always on and needs `KUTUPHANE_RERANK_MODEL`. |
| `KUTUPHANE_RERANK_OPENAI_URL`, `_KEY`, `_CLASS` | none; `compose.yaml`: fixed `http://embedder:8000`, `not-a-secret`, `local` | As for embeddings. |
| `KUTUPHANE_EMBEDDER_THREADS`, `KUTUPHANE_EMBEDDER_MEMORY` | `compose.yaml`: `4`, `6g` | Compose settings of the `embedder` service (CPU threads, memory limit); Core does not read them. |
| `KUTUPHANE_LLMDAP_ROUTES` | `routes.local.json` | Full compose: LLMDAP routes file in `deploy/llmdap/config/`: `routes.local.json`, `routes.json` (stub models) or `routes.hosted.json`. |
| `KUTUPHANE_LLMDAP_OFFLINE` | `true` | Full compose: `false` gives LLMDAP's network `outbound` a way out, for a hosted decision model ([install.md](install.md#local-models)). Any other value stops compose. |
| `KUTUPHANE_VLLM_IMAGE` | `vllm-node:latest` | Compose profile `gpu-rerank`: local vLLM image of `reranker-gpu`, never pulled. |
| `KUTUPHANE_INDEX_BATCH` | `8` | Passages per embedding call. |
| `KUTUPHANE_INDEX_BATCH_CHARS` | `8000` | Characters per call. A longer passage goes alone. |
| `KUTUPHANE_INDEX_CONCURRENCY` | `1` (at most 4) | Embedding calls in flight. |
| `KUTUPHANE_JOB_WORKERS` | `1` | Background answer workers. `0` runs no jobs. |
| `KUTUPHANE_NOTE_WRITES_PER_DAY` | `500` | Writes (notes, links, outcomes) per principal per day. |
| `KUTUPHANE_NOTE_DUP_SIMILARITY` | `0.90` | Similarity threshold for duplicate note candidates. |
| `KUTUPHANE_REPO_ROOTS` | compose: `/srv/repos` | Absolute directories, `:`-separated, that can hold code mirrors. |
| `KUTUPHANE_REPO_DIR` | `./deploy/repos` | Compose: host directory mounted read-only at `/srv/repos`. |
| `KUTUPHANE_SIGNING_KEY` | none | This installation's Ed25519 package signing key (`export`, `erase run`, `erase reapply`). |
| `KUTUPHANE_SIGNING_KEY_FILE` | none | Compose, with `compose.erasure.yaml` only: host path of that key, mounted read-only in `publisher`. |
| `KUTUPHANE_ERASURE_DIR` | none | Compose, with `compose.erasure.yaml` only: host folder for the external erasure list, writable in `publisher`. |
| `KUTUPHANE_SKILLSPECTOR_BIN` | none | Installed SkillSpector. Without it, skills are not scanned. |
| `KUTUPHANE_SKILLSPECTOR_ALLOW_VERSION` | none | One SkillSpector version allowed in place of the tested one. |
| `KUTUPHANE_SKILLSPECTOR_TIMEOUT` | `120` | Seconds per SkillSpector call. A timeout is a failed scan, which blocks. |
| `KUTUPHANE_SKILLSPECTOR_PROXY` | none | Proxy for SkillSpector. A dead port (`http://127.0.0.1:9`) blocks its OSV.dev requests. |
| `KUTUPHANE_DEV` | none | `1` enables `dev-keys` and `dev-token`. Development machines only. |
| `KUTUPHANE_PROBE_TOKEN` | none | Access token for `deploy/mcp_probe.py`, never printed. |

Curator web settings (`KUTUPHANE_CURATOR_WEB_DSN`, `KUTUPHANE_WEBAUTHN_RP_ID`, `KUTUPHANE_WEBAUTHN_ORIGIN`,
`KUTUPHANE_CURATOR_URL`, `KUTUPHANE_CONFIRM_HOURS`): [install.md](install.md#curator-web).

The host CLI reads no compose file (G13); an empty value is not set. Only `KUTUPHANE_OIDC_AUDIENCE` and
`KUTUPHANE_CONFIRM_HOURS` (`24`) have their compose default in the code. On the host, set the addresses and paths
(`KUTUPHANE_DSN`, `KUTUPHANE_CURATOR_WEB_DSN`, `KUTUPHANE_OIDC_JWKS`, `KUTUPHANE_LLMDAP_URL`, `KUTUPHANE_REPO_ROOTS`),
routes, models and route classes; else the command stops and names the variable. A route class has no default:
`local` skips the egress check, so set it only for an on-premises route. Else the CLI stops before publishing:
`LLMDAP not configured: set KUTUPHANE_LLMDAP_EMBED_ROUTE_CLASS (…: local or cloud …)`.

### Direct model providers

Answers (and question translation), embeddings and reranking can go to an OpenAI-compatible endpoint instead of LLMDAP
(D88). Each of the three stages has its own provider (`KUTUPHANE_ANSWER_PROVIDER`, `KUTUPHANE_EMBED_PROVIDER`,
`KUTUPHANE_RERANK_PROVIDER`; unset or empty is `llmdap`, as before). The rerank endpoint is any server compatible with
`POST /v1/rerank` as served by the bundled model server (`deploy/models/server.py`), vLLM or TEI: the request has
`model`, `query`, `documents` and `top_n`; the answer has `results[]` with `index` and `relevance_score`.

- `…_OPENAI_URL` is the base address without `/v1`: Core adds `/v1/embeddings`, `/v1/chat/completions` or
  `/v1/rerank`. `…_KEY` is the
  API key, sent only as the bearer. Give it in the environment and nowhere else; it is never logged and never in
  `model_call` or an error text. Redirects are not followed, so the key never goes to another host.
- `…_OPENAI_CLASS` says whether the provider keeps the data on premises: `local` or `cloud`. It has no default.
  A missing URL, key or class, or any other class, stops the server and the CLI at start-up and names the setting. So
  does any provider value other than `llmdap` or `openai`. A `cloud` provider must use an `https` URL; `local` may
  use `http`. A `cloud` URL with `http` stops start-up: `KUTUPHANE_…_OPENAI_URL must be https when
  KUTUPHANE_…_OPENAI_CLASS is cloud`.
- The checks are those of LLMDAP calls, and they run before the call: a passage whose kstd rights do not allow
  `ai_input` is never sent, and a `local_only` book never goes to a `cloud` provider (the call is refused and nothing
  is sent). Every call, also a refused one, is a `model_call` row. Its `route` is `openai:<host>:<port>`.
- The provider gets the model, the input and the key only: no `x-llmdap-*` header, so it does not learn who asks.
  A direct call has no LLMDAP audit record: `kutuphane explain` shows it with `llmdap_status` `direct`, and `model_call`
  is its whole record.
- Without an answer model the server does not list `ask_library` or the job tools, as before: with
  `KUTUPHANE_ANSWER_PROVIDER=openai` the server refuses to start without `KUTUPHANE_ANSWER_MODEL`.
- Vectors are stored with the model name. Another provider for the same model name must give the same vectors; else
  use a new `KUTUPHANE_EMBED_MODEL` name and run `kutuphane index` again (a width change is refused).
- `compose.yaml` sets the embeddings and rerank provider to its own [embedder](#standalone-embedder).
  `deploy/compose.full.yaml` sets none of these variables. Core's compose networks have no route out: give Core a
  network path to the endpoint before you set a hosted provider.

### Standalone embedder

`compose.yaml` runs a local CPU model server, `embedder` (image `ghcr.io/ekaynac/kutuphane-models:${KUTUPHANE_VERSION}`,
the code of `deploy/models`): `BAAI/bge-m3` embeddings (`/v1/embeddings`, 1024 dimensions) and
`BAAI/bge-reranker-v2-m3` rerank (`/v1/rerank`), at the Hub commits pinned in `deploy/models/server.py`. Core calls it
through the direct provider (`KUTUPHANE_EMBED_PROVIDER=openai`, `…_OPENAI_URL=http://embedder:8000`, class `local`);
the call stays on the internal network `models` and is a `model_call` row with route `openai:embedder:8000`. The key
`not-a-secret` is a placeholder that the server ignores. `GET /v1/health` shows `embedding` and `rerank` `true`, and
`chat` `null` until you set an answer model.

- The weights (about 4.5 GB) are in the volume `models`. The one-shot `models-fetch` puts them there at the first
  `up`; it is the only service with a way out to the Hugging Face Hub, and `embedder` waits for it. A later `up`
  downloads nothing. With no route to the Hub, a volume that already has the two commits is enough
  ([pre-seed](install.md#model-weights-and-offline-install)).
- Needs about 1 GB of memory when idle and up to 4 GB while it works (limit `KUTUPHANE_EMBEDDER_MEMORY`, default `6g`);
  `KUTUPHANE_EMBEDDER_THREADS` (default `4`) CPU cores. It serves one request at a time (G18): a large `index` makes
  searches wait.
- **No model server** (the old light behaviour: full text search only): add the override file
  `compose.nomodels.yaml` to every command: `docker compose -f compose.yaml -f compose.nomodels.yaml up -d --wait`
  (also `down`, `ps`, `logs`; or `COMPOSE_FILE=compose.yaml:compose.nomodels.yaml` in `.env`). Core no longer waits
  for the embedder, `embedder` and `models-fetch` do not start (nothing is downloaded), and both stages use the
  provider `llmdap` with no LLMDAP settings: Core calls no model, and `/v1/health` shows `embedding` and `rerank`
  `null`. On an install that ran the embedder, the same `up` leaves the old containers running: stop them once with
  `docker compose -f compose.yaml -f compose.nomodels.yaml stop embedder` (then `rm -f embedder models-fetch`). The `models` volume stays.
- **Another embedder**: use the same override. It gives no default URL, key or class, so set all three for each stage
  in `.env` with `KUTUPHANE_EMBED_PROVIDER=openai` (and the rerank twin) and the model: `…_OPENAI_URL`, `…_OPENAI_KEY`,
  `…_OPENAI_CLASS` (`local` or `cloud`). Without a class (or a URL, or a key) Core does not start and its log names the
  setting. The class `local` belongs only to the bundled `http://embedder:8000` in `compose.yaml`: it skips the egress
  check, so a URL of yours never inherits it. A `cloud` class sends no `local_only` book and needs `https` and a
  network path for Core. Vectors of another model need `kutuphane index` again.
- **Answers**: the answer model is not set. Name an OpenAI-compatible server (hosted, or a local vLLM) in `.env`:
  `KUTUPHANE_ANSWER_PROVIDER=openai`, `KUTUPHANE_ANSWER_OPENAI_URL`, `KUTUPHANE_ANSWER_OPENAI_KEY` (a real secret, only
  in `.env`), `KUTUPHANE_ANSWER_OPENAI_CLASS` (`local` or `cloud`) and `KUTUPHANE_ANSWER_MODEL`. Core needs a network
  path to that server: add a network with a route out to the `core` service in an override file.

### More than one token issuer

To trust more issuers (#157), for example an application that signs its own tokens, set `KUTUPHANE_OIDC_ISSUERS` to
a JSON file:

```json
[{"issuer": "<the exact iss of the application's tokens>",
  "audience": "<the aud of its tokens, for example kutuphane>",
  "jwks": "/etc/kutuphane/<application>-jwks.json",
  "principal_prefixes": ["user:<application>.", "agent:<application>-"],
  "curate": false}]
```

| Key | Rule |
|---|---|
| `issuer` | Required. Compared exactly with `iss`. Not the primary issuer; each issuer once. |
| `audience` | Required. The `aud` that its tokens must carry. |
| `jwks` | Required. Path of its JWKS file. |
| `principal_prefixes` | Required, one or more: `user:` or `agent:` and the start of a name (`a-z`, `0-9`, `.`, `_`, `@`, `-`). Its tokens name only principals under these prefixes, and only its tokens may name them. Prefixes of two issuers never overlap. |
| `curate` | Default `false`: `kutuphane grant <book> curate <principal>` refuses a principal under its prefixes. |

A file that breaks a rule stops the server, naming `KUTUPHANE_OIDC_ISSUERS`. Grant as usual
(`kutuphane grant book:<slug> read user:<application>.<name>`). With compose, mount the files into `core`.

### A single-host orchestrator without an IdP

Use this when an orchestrator runs unattended on the Kütüphane host and there is no IdP (#73). The orchestrator
signs its own short-lived tokens. Kütüphane keeps only its public key, in an issuer entry of
`KUTUPHANE_OIDC_ISSUERS`. Do not use `dev-token` for this: `KUTUPHANE_DEV=1` is for development machines only, and
its signing key must stay next to the orchestrator.

1. In the orchestrator, make an Ed25519 key once. The private key goes to a mode-600 file that only the
   orchestrator reads; the public key goes as a JWKS to a path that the Kütüphane operator gives:
   ```python
   import json, os, jwt
   from cryptography.hazmat.primitives import serialization
   from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
   key = Ed25519PrivateKey.generate()
   with os.fdopen(os.open("<private key file>", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
       f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption()))
   jwk = json.loads(jwt.algorithms.OKPAlgorithm.to_jwk(key.public_key()))
   with open("<JWKS file>", "w") as f:
       json.dump({"keys": [{**jwk, "kid": "<orchestrator>-1", "use": "sig", "alg": "EdDSA"}]}, f)
   ```
2. The issuer entry (the table above), with `curate` absent:
   ```json
   [{"issuer": "https://<host>/<orchestrator>-issuer", "audience": "kutuphane",
     "jwks": "/home/<user>/.config/kutuphane/issuers/<orchestrator>-jwks.json",
     "principal_prefixes": ["agent:<orchestrator>-"]}]
   ```
3. Set `KUTUPHANE_OIDC_ISSUERS` for Core and for the CLI, and restart Core.
4. Before each call (or before the last token expires), the orchestrator signs a new token:
   ```python
   import time, jwt
   from cryptography.hazmat.primitives import serialization
   with open("<private key file>", "rb") as f:
       key = serialization.load_pem_private_key(f.read(), password=None)
   now = int(time.time())
   token = jwt.encode({"iss": "https://<host>/<orchestrator>-issuer", "aud": "kutuphane",
                       "sub": "<orchestrator>-mcp", "kutuphane/principal_type": "agent",
                       "iat": now, "exp": now + 300}, key, algorithm="EdDSA", headers={"kid": "<orchestrator>-1"})
   ```
5. Check one real token: `kutuphane whoami < <token file>` prints `"principal": "agent:<orchestrator>-mcp"`.

Rules:

- `iss` is exactly the `issuer` of the entry. `sub` gives the principal: `agent:<sub>` with the claim
  `kutuphane/principal_type: agent`, else `user:<sub>`. A principal outside `principal_prefixes` gives
  `unauthenticated: issuer <issuer> may not name <principal>`.
- Kütüphane accepts any `exp`. Keep tokens short (5 minutes): a stolen token is valid until it expires, plus 30 s.
- Each token has a `kid` that is in the JWKS. Else: `no unique signing key for token`.
- After the restart, only this issuer can name principals under its prefixes. A `dev-token` for
  `agent:<orchestrator>-mcp` is then refused. The grants stay: they name the principal, not the issuer.
- `kutuphane grant <book> curate agent:<orchestrator>-…` is refused.
- Core reads the JWKS files only at start. To rotate a key: add the new public key to the JWKS (keep the old one),
  restart Core, and sign with the new key. When the last token of the old key has expired, remove the old key and
  restart Core again.

### LLMDAP as its own compose project (#242)

**Not usable with LLMDAP's official compose yet:** its network `llmdap` is not `internal`, so model servers that join
it get an outbound route. Until LLMDAP makes it internal (ekaynac/LLMDAP#281), do not attach model servers to it; on
Spark this setup is not applied before that change.

LLMDAP can run as its own compose project `llmdap` (network `llmdap`, bridge published on `127.0.0.1:8787`). Then
`deploy/compose.full.yaml` does not start its own `llmdap` service: leave out profile `app` for it, and run Core as a
host process or on a network that reaches the bridge.

1. Start the LLMDAP project first; its network must exist.
2. Set `KUTUPHANE_LLMDAP_URL` to the address the bridge publishes, for example `http://127.0.0.1:8787` for a Core on the
   host. `GATEWAY_ALLOWED_HOSTS` of the bridge must contain the host name that Core uses in that URL.
3. Add `deploy/compose.external-llmdap.yaml`. It joins `embedder`, `spark-chat`, `reranker-gpu` and `model-stub` to the
   external network named by `LLMDAP_NETWORK` (default `llmdap`), so the bridge reaches them by the same service names.
   Their own networks stay, including the internal `models`. The external network must be `internal: true`: do not
   attach model servers to a network that has outbound access, because they would get a route out.
4. Set `KUTUPHANE_VERSION` (and `KUTUPHANE_DB_PASSWORD`) for every compose command with these files: the file
   interpolates Core's image even when its profile is off.

```sh
docker compose -f deploy/compose.full.yaml -f deploy/compose.external-llmdap.yaml \
  --profile local-models --profile gpu-rerank up -d
```

### A shared LLMDAP (D76)

One LLMDAP can serve several products, each with its own subject key (D52); Kütüphane's is `svc-kutuphane`.

1. Set `KUTUPHANE_LLMDAP_URL`; Core must reach it. `deploy/compose.full.yaml` always starts its own `llmdap` (profile
   `app`, internal `gateway` network): put the shared gateway on a network that `core` joins.
2. Put the subject key in `KUTUPHANE_LLMDAP_KEY`; its hash goes in the gateway's keys file.
3. Set `KUTUPHANE_LLMDAP_ROUTE`, `KUTUPHANE_LLMDAP_EMBED_ROUTE`, `KUTUPHANE_LLMDAP_RERANK_ROUTE`, with class and
   model. Each route needs `p, svc-kutuphane, llm:invoke, llm/<route>`.
4. `GET /v1/health` makes one real call per route (purpose `health`).

Each call sends `x-llmdap-purpose` (`answer`, `search`, `index`, `translate`, `rerank`, `note`, `decide`, `health`).
The LLMDAP correlation id is `<our id>.<n>`, or `<caller id>.<our id>.<n>`
([http-api.md](http-api.md#15-correlation-id)).

## 2. Ingest a folder into a book

```sh
KUTUPHANE_CURATOR_DSN=… kutuphane grant book:<slug> curate user:<name>      # once per book, before the first ingest
KUTUPHANE_CURATOR_DSN=… kutuphane ingest <folder> --book <slug> --by user:<name> \
  --sensitivity normal --egress local_only --protection standard
kutuphane show <slug>
```

Publishing is a curator act (D85). `ingest`, `approve-import` and `reject-import` need the owner credential
(`KUTUPHANE_CURATOR_DSN`), and the `--by` person must hold `curate` on the book now. Without either, the command
refuses and publishes nothing; the error names the `grant` command that fixes it. For a new book, grant `curate`
first (a grant on a book that does not exist yet is accepted), then ingest.

| Option | Meaning |
|---|---|
| `path` | A folder or a single file. |
| `--book` | The book slug, for example `kvkk`. Required. |
| `--title` | The book title. |
| `--sensitivity` | `normal` or `restricted`. Required. |
| `--egress` | `local_only` or `cloud_ok`. Required. `local_only` text never goes to a `cloud` route. |
| `--protection` | `standard`. Required. |
| `--profile` | Reading profile: `chunked` or `whole`. |
| `--accept-finding` | `PATH@sha256:DIGEST:RULE`: accept one reviewed finding. Repeatable. |
| `--deny-names` | A file of names to find as personal data. |
| `--by` | Who publishes, default `user:<the CLI user>`. Must hold `curate` on the book. |

Each `ingest` publishes a new version. The publications of one book are written one at a time, at the end of
`ingest` or `approve-import`; the publication time is the server clock at that moment, and always later than the
book's previous publication (also when the clock was set back). `show` lists the current versions and files. Each
publication records its
facts (#160, D85): `acceptance` (`kind`, `by`, `at`, `legacy`), and `channel` (`ingest`, or `import` for
`approve-import` with its `--by`). `show`, `GET /v1/books`, `list_books`, the file list, search hits and
`open_citation` show them (for a package also the signing key and sequence). `kind` is `operator_cli` for a
version published by `ingest` or `approve-import`: the owner credential was used and `by` is the person the operator
named, who holds `curate`. It is not a passkey proof. `legacy: true` marks a version from before migration 051; it
is never upgraded. `channel`, `issuer_key` and `sequence` are `null` before migration 045. The database refuses a
publication from the app role: the server and every agent-reachable process cannot publish.

### What is searched

Markdown, PDF text layers, `.jsonl` and `.ndjson` (one passage per record), the visible text of `.html`, and as plain
text `.txt`, `.json`, `.yaml`, `.toml`, `.sh`, `.py`, `.js`, `.ts`, `.xml`, `.csv` and `.mdc`. Text must be UTF-8
without NUL bytes; passages record their start `line`. Other files are stored and readable, but not searched.

A file that cannot be extracted (a PDF without text layer, an unreadable or encrypted PDF, a text file that is not
UTF-8) is stored, not indexed. `ingest`, `approve-import` and `show` list it in `quarantined`, and stderr says
`quarantined (stored, not indexed): <path>: <reason>`. A new version that fixes it indexes it.

### What is refused

These refuse the whole book:

- a `kstd.yaml` that cannot be read (a `kstd-check` error; a warning does not refuse, [kstd.md](kstd.md#validation));
- a symlink, a path violation or a size violation;
- markdown that is not UTF-8 or has invalid frontmatter;
- a credential-like file name (`credentials.json`, `*.env`, `id_rsa`, key stores, `settings.local.json`) or text
  (keys, tokens, passwords, private key blocks; not placeholders such as `${PASSWORD}`, `<your-key>`, `changeme`, or
  constants such as `token: refresh_token`);
- in a `cloud_ok` book only: a personal-data finding in a file that can go to a model.

The scan reads the original and the extracted text. The error gives path, line and rule (for example
`assigned-credential`, `api-key`), never the matched text.

To accept a reviewed false positive for exactly that content, take its digest (`sha256sum <folder>/<path>`) and add
`--accept-finding '<path>@sha256:<digest>:<rule>'`. It covers only that rule in that content; a changed file is
refused again, and an acceptance that matches nothing refuses the ingest. The publication lists `accepted_findings`
(result, `show`, stderr). Give `kstd-init` and `kstd-check` the same values. `receive` accepts nothing.

### Personal-data and fleet-data findings

`ingest`, `kstd-init` and `kstd-check` also find personal and fleet data. A finding is a labelling question: it does
not refuse a `local_only` book.

| Rule | Finds | Is not a finding |
|---|---|---|
| `private-ipv4` | 10/8, 172.16/12, 192.168/16, 100.64/10 (for example a tailnet) | a version (`v10.0.0.1`, `version: …`, `==10.1.0.2`), an OID, the block itself (`10.0.0.0/8`), loopback, link-local, the RFC 5737 documentation ranges, public addresses |
| `private-ipv6` | unique local addresses (fc00::/7) | the block itself (`fd00::/8`), loopback, link-local, `2001:db8::/32` |
| `email` | an e-mail address | `example.com`, `*.example`, `*.test`, `*.invalid`, `*.localhost`; no-reply addresses; `git@github.com:org/repo`; `icon@2x.png` |
| `phone` | `+` and 8–15 digits, a `tel:` URI, or a number after `tel`, `phone`, `telefon`, `gsm`, `mobile`, `cep`, `fax` | a time zone (`+0300`), an amount (`+10 000 000`), digits without `+` or a phone word |
| `listed-name` | a name of the `--deny-names` file | a name inside a longer word |

The `--deny-names` file has one name per line (`#` comments), at least 3 characters; case is ignored, and a space
matches any space. Keep it outside the folder: it is personal data itself. Give all three commands the same file.

- Each finding: `personal-data finding (labelling, not refused): <path> line <n> (<rule>)`; then a count line such
  as `personal-data findings: email 1, listed-name 44 (12 files)` or `personal-data findings: none` (stderr for
  `ingest`, stdout for `kstd-init` and `kstd-check`). The matched text is never shown or stored.
- The publication records unaccepted findings in `data_findings` (path, digest, rule, lines). `kstd.yaml` is not
  scanned. `kstd-init` writes `personal_data: unknown` for such files ([kstd.md](kstd.md#personal-data-findings)).
- In a `cloud_ok` book, `ingest` and `approve-import` refuse a file with a finding unless its `ai_use.ai_input` is not
  `y`. Accept the reviewed finding (`--accept-finding '<path>@sha256:<digest>:email'`), set `ai_input: n`, or use
  `--egress local_only`.

### Agent instructions (K3)

Hidden paths stay out (`.git/`, `.env*`, dotfiles), except the agent folders `.claude/` (`agents`, `commands`,
`rules`, `skills`, `hooks`, `CLAUDE.md`), `.cursor/rules/`, `.github/` (`copilot-instructions.md`, `instructions/`,
`prompts/`, `agents/`, `chatmodes/`), `.agents/` and `.codex/`.

Agent instructions are: files in these folders or in a skill folder (next to `SKILL.md`); files whose names start
with `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `SKILL.md` or `copilot-instructions.md`; `.mdc` rules;
`.instructions.md`, `.prompt.md`, `.agent.md`, `.chatmode.md`; files with a frontmatter type such as `skill`. People
read them with `read`; an agent also needs `activate`. Books from an older reader keep their old index until you
ingest them again (new profile id); migration 011 marks stored passages that the wider K3 rule makes instructions.

### Skill scan (SkillSpector, D71)

With `KUTUPHANE_SKILLSPECTOR_BIN` ([install](install.md#optional-skillspector); offline: `SKILLSPECTOR_TARBALL`,
`SKILLSPECTOR_WHEELS`), ingest, rescan and `receive` scan each skill folder. Without it, each skill is `not_scanned`.
`DO_NOT_INSTALL`, incomplete coverage and a failed scan block agents (the ingest continues); `CAUTION`, `SAFE` and
`not_scanned` do not. A scan is a proposal (origin `tool`), never an approval. Details:
[security.md](security.md#skill-scan-skillspector). `ingest` prints `skill_scans` and names blocked or unscanned
skills on stderr.

```sh
kutuphane skill show <book>                    # scans, findings, blocks and clearances of the current version
KUTUPHANE_CURATOR_DSN=… kutuphane skill clear <book> <skill-folder> --curator user:<name> --reason '…'
kutuphane skill rescan [--book <book>]         # scan again after a SkillSpector update
```

- `skill clear` (curator act) covers only those files and that report; one clear lifts the block and its copies
  (`carried_from`). A later `SAFE` scan never lifts a block.
- An untested version is refused unless `KUTUPHANE_SKILLSPECTOR_ALLOW_VERSION` names it. A new version marks old
  results `stale`; a stale block stays until cleared.
- After an upgrade to migration `022_skill_block_carry.sql`, run `kutuphane skill rescan` once.
- Check an installed SkillSpector: `KUTUPHANE_SKILLSPECTOR_BIN=… pytest tests/test_skillspector_contract.py`.

### kstd manifest

A `kstd.yaml` gives the rights, origin and validity of the files ([kstd.md](kstd.md)). These commands use no database:

```sh
kutuphane kstd-init <folder> --issuer 'ACME <kb@acme.example>' [--source-repo <repo> [--commit <rev>]]
kutuphane kstd-check <folder>
```

`kstd-init` states no `ai_use` term: until you state them, no file is indexed or sent to a model. `--source-repo`
proposes `origin: model` or `unknown` from commit trailers
([kstd.md](kstd.md#origin-proposals-from-a-source-repository)).

### Re-index and note citations

A new profile or content version gives passages new handles. The publication maps each passage that a note cites or
links (`about`, `derived_from`) to the same path in the new version (#140): `exact` (same text); else `overlap` (the
largest share of word pairs, at least half; when the content changed, the passage must hold the whole old text with
operators and case); else `none` (the citation shows `stale`). The result has `passage_map` (`passages`, `added`,
`exact`, `overlap`, `none`); stderr names passages with no successor. Readers add `status` (`current`, `moved` with
`moved_to` and `match`, `stale`) ([agent-memory.md](agent-memory.md#5-follow-links)).

For a book published before migration 040, run once (idempotent; then apply `deploy/db-roles.sql` again):

```sh
kutuphane reindex-map <book> [--dry-run]
```

## 3. Indexing

Set `KUTUPHANE_LLMDAP_EMBED_ROUTE`, `KUTUPHANE_LLMDAP_EMBED_ROUTE_CLASS` and `KUTUPHANE_EMBED_MODEL` for hybrid
search. `ingest` and `approve-import` then embed the new version; `index` adds missing vectors:

```sh
kutuphane index <book> [--batch N] [--batch-chars N] [--concurrency N]
```

Without the route, `index` exits 1: `no embeddings route: set KUTUPHANE_LLMDAP_EMBED_ROUTE`. With
`KUTUPHANE_EMBED_PROVIDER=openai`, the route is not needed ([direct providers](#direct-model-providers)).

- **G17:** a vector whose text, model and width did not change is copied from the same book, never from another book
  (`vectors_reused`; new ones are `vectors_embedded`).
- **G12:** a settings error stops before publication. If indexing fails after it, the result adds `index_error` or
  `failed` and `not_attempted`, and the exit code is 3. Run `index` later.
- A failed call is retried twice (5 s, 10 s). After 3 failed batches in a row, the rest is `not_attempted`.
- **G18:** the CPU embedder serves one request at a time, so searches wait. The options override
  `KUTUPHANE_INDEX_*`. `nice` and `ionice` do not help: the embedder container does the work. For low priority,
  publish first, index later with small calls, concurrency 1:

```sh
env -u KUTUPHANE_LLMDAP_EMBED_ROUTE kutuphane ingest <dir> --book <slug> …   # live now, full text search
KUTUPHANE_INDEX_BATCH=4 KUTUPHANE_INDEX_BATCH_CHARS=4000 kutuphane index <slug> # later
```

### Reranking

Set `KUTUPHANE_LLMDAP_RERANK_ROUTE`, `KUTUPHANE_LLMDAP_RERANK_ROUTE_CLASS` and `KUTUPHANE_RERANK_MODEL`. The
reranker reorders the top 30 hybrid hits on their first 1,200 characters (G26). `rerank-gpu` takes 0.2–0.3 s instead
of 11–25 s on `rerank` (CPU), same top 8.

## 4. Search and ask from the CLI

```sh
kutuphane search <principal> '<query>' [-k K] [--on-behalf-of user:<name>]
kutuphane ask <principal> '<question>' --model <model> [--on-behalf-of user:<name>]
kutuphane reopen <principal> <answer_id>
kutuphane read <principal> <book> <content_id> <path>
```

The principal is `user:<name>` or `agent:<name>`. `search` returns `citation`, `page`, `line`, `score`, `text`,
`item` (kstd rights) and `quoted_records` ([concepts.md](concepts.md#records-that-a-passage-repeats)); `-k` is 1–50,
default 8. `ask` needs the LLMDAP variables and prints the answer and `correlation_id`. `reopen` shows a stored answer
without a model call. `read` writes the file bytes through the authorization gate. Queries are at most 1,000
characters; each process caches 256 query vectors (4 MiB).

### Scope filters (G14)

`search` and `ask` take the same filters, applied before ranking. A filter never adds a book; an unreadable book
gives the same empty result as a missing one.

| Option | Meaning |
|---|---|
| `--book <slug>` | Only this book. Repeatable. |
| `--path <prefix>` | Only paths with this prefix, for example `data/`. |
| `--origin <origin>` | Only this kstd origin: `human`, `assisted`, `model`, `tool`, `unknown` (also a book without `kstd.yaml`). Repeatable. |
| `--acceptance <kind>` | Only books whose current version was accepted this way (D85): `curator_passkey`, `operator_cli`, `consumer_attested`, `policy`, `none`. Repeatable; at least one kind (leave it out for no filter). Notes are not filtered. |
| `--current-only` | Only files whose kstd validity includes now. |
| `--platform <name>` | Request context (#137): leave out files whose `applies_to` names other platforms. |
| `--version <version>` | Request context: leave out files whose `applies_to` range does not hold it (for example `7.0.3`). |

A file without `applies_to` matches every request. A file whose bound the context contradicts is left out (it takes
no place in `k`). A bound with no context value keeps the file with `item.scope` `needs_context`; else `item.scope` is
`unbounded` or `match`. `open_citation` and stored answers have no context. Book passages have no rule authority;
journal `rule` notes use the same test (`excluded.needs_context` in `query_notes`).

### One book per scope (#138)

Grants cover a whole book (G10). For roles that see one scope only: put each scope in its own book
(`site-kayseri`, `site-ankara`), shared content in one `shared` book (no copies), and give each role `read` on its
book and `shared`; same for journals. Search with no filter or `--book site-kayseri --book shared`. The pre-filter
reads only readable books, so scope A never gets a scope-B passage, note or link (`tests/test_book_per_scope.py`).

### Answers

- In the language of the question (Turkish or English, G20), about 150 words.
- The model gets the first 2,400 characters of each passage; stored sources keep all (G26).
- References: `[2]`, `[2,3]`, `[2-4]`, `[2–4]` (G21). An unknown number or malformed group (`[1-2-3]`) refuses the
  answer.
- Citations give `line` (`null` for HTML, PDF) and, for JSONL, `record` (from 1, blank lines not counted; `null` for a
  `whole` passage unless the file has one record, G15), also in `reopen` and job results.
- **Two languages (G19):** with Turkish and English passages, the model translates only the question
  (`temperature` 0), a second search runs, the merged passages are authorized again and reranked against the
  question in their language. Without a translation, up to 2 other-language passages of the top 8 keep a place.
- **Recent things (G22):** "recent", "latest", "son", "en yeni" rank the top 16 by relevance and date: kstd
  `valid_from`, else the first date or ISO week in the path (`brief-2026-W40.json`), else JSONL `classified_at`;
  never a date from the text, never after tomorrow. `valid_from` and `valid_to` keep their time; a date alone is 00:00
  UTC.

## 5. Trust, grants and delegations

### Grants

```sh
kutuphane grant book:<slug> <mode> <subject>          # prints the grant id; a book that does not exist yet: a note on stderr
kutuphane revoke book:<slug> <mode> <subject>         # prints revoked
kutuphane grant role:<name> member user:<name>
kutuphane delegate user:<name> agent:<name> book:<slug> read --hours 8 --purpose '<why>'
kutuphane undelegate <id>
kutuphane keygen <private_key>
kutuphane trust <public_key> --fingerprint <fingerprint> --name <name> --by user:admin
kutuphane untrust <fingerprint>
```

| Mode | Meaning |
|---|---|
| `discover`, `use` | Reserved: grantable, but no code path checks them today. |
| `read` | Read and search the book. |
| `activate` | An agent can use agent instructions (K3) from the book. |
| `propose` | Write notes, links and outcomes in a journal. |
| `curate` | Change the Standing of notes. Users only, never delegated. Needs `KUTUPHANE_CURATOR_DSN`, else exit code 2. |
| `member` | With `role:<name>`: add the subject to the role. |

The subject is `user:<name>`, `agent:<name>` or `role:<name>#member`. An agent that acts for a person needs a live,
time-boxed, one-level delegation (`delegate` prints `id` and `expires_at`); it can carry every mode except `curate`.
Confirm a fingerprint out of band before `trust`.

Development machines only (`dev-keys` writes a mode-600 key and a JWKS for `KUTUPHANE_OIDC_JWKS`; production:
[security.md](security.md)):

```sh
KUTUPHANE_DEV=1 kutuphane dev-keys <directory>
KUTUPHANE_DEV=1 kutuphane dev-token <sub> --private-key <key> --issuer <issuer> [--audience <aud>] [--agent] [--act <agent>] [--client-id <id>]
```

## 6. Journals

A journal is a book of agent notes ([agent-memory.md](agent-memory.md)).

```sh
kutuphane journal create adc-memory --search y --ai-input y \
  --sensitivity normal --egress local_only --protection standard --by user:admin
kutuphane grant book:adc-memory propose agent:adc
KUTUPHANE_CURATOR_DSN=… kutuphane grant book:adc-memory curate user:ayse
```

`--search {y,n}` (full text and vectors) and `--ai-input {y,n}` (text may go to models) are required; `--train {y,n}`
(training export) defaults to `n`; `--title` defaults to the slug; `--sensitivity`, `--egress`, `--protection` and
`--by` (administrator) are required. `journal restrict <book>` tightens with `--no-search`, `--no-ai-input`,
`--no-train`; to loosen, create a new journal. `ingest` and `approve-import` refuse a journal slug.

### One call for an agent (#200)

`agent add` gives an agent its journals in one call, as the owner (`KUTUPHANE_CURATOR_DSN`):

```sh
kutuphane agent add omp-kutuphane --journal --shared omp-shared --curator user:ekaynac
kutuphane agent add omp-default --shared omp-shared --curator user:ekaynac
```

- The principal is `agent:<name>`. `--journal` is its own journal, named `<name>`; `--shared <journal>` (repeatable)
  is a journal that several agents use. Give at least one of them.
- A journal that does not exist is created as a private journal: `--search y --ai-input y --train n
  --sensitivity restricted --egress local_only --protection standard`, with `--by` the curator. An existing journal
  stays as it is. A book that is not a journal refuses the call.
- On each journal: `propose` and `read` for the agent, `curate` and `read` for the curator (a user).
- All or nothing: a refusal writes nothing. A second run adds only what is missing, also a grant that was revoked.
- stderr says `note: created a new journal <slug>` for each journal that this call created (none on a second run).
  `kutuphane grant book:<slug> …` on a book that does not exist yet still writes the grant, and says
  `note: book <slug> does not exist yet; the grant applies when it is created` on stderr (a typo shows here).
- The output lists the journals (`created`), the grants with their ids, and `token`: the `dev-token` command when
  `KUTUPHANE_DEV=1`, else a pointer to [your own issuer](#a-single-host-orchestrator-without-an-idp).

For other settings (`normal`, `--train y`), use `journal create` and `grant`.

### Private journals (customer-confidential project memory)

Create the journal with `--sensitivity restricted --egress local_only`. Then:

| Path | What Kütüphane does |
|---|---|
| Package (`export`) | Refused. |
| Decision export, journal export | The journal is refused for journal export. Its notes, and notes in any journal derived from them (`derived_from`, at any depth), are left out (`restricted` in the summary). |
| Training (`--train y`) | Refused at `journal create`. |
| Own model calls | Only `local` routes; a `cloud` route is refused before the call (`not_sent:egress_policy`), also for derived notes. |
| Agents through MCP and HTTP | Only principals with `read` get the text. Kütüphane cannot see where an agent's model runs: grant `read` only to local-model agents, or use `--ai-input n` (`text: null` for model readers). |

### Import a local memory

An orchestrator moves a local memory (for example nöbetçi-mcp in SQLite) into a journal once:

```sh
kutuphane grant book:nobetci-memory propose user:ayse
kutuphane note import nobetci-memory nobetci.jsonl --by user:ayse
```

- Format: [agent-memory.md](agent-memory.md), section 11. At most 10,000 records and 64 MiB; no daily write limit.
- `--by` needs `propose` on the journal and `read` on each cited book. A `user:` importer gives origin `unknown`, an
  `agent:` importer `model`. Each record becomes a `pending` note.
- The file is validated first (a wrong line writes nothing; the message names up to 5 lines), then written in one
  transaction. Imported ids are `unchanged` on a repeat.
- With an embeddings route, new notes get vectors after the commit (egress checked).
- No MCP tool or HTTP route imports; agents use `propose_note`.
- Report: `created`, `existing` (same bytes already a note), `unchanged`, `links`, one item per record. Exit 3: no
  right or not a journal; 2: file refused.

### Export a journal

```sh
kutuphane journal export adc-memory --out adc-memory.jsonl --by user:ayse
```

- The `note import` shape plus the Standing history, writers, outcomes and `ai_use`. `--out` must be a new file
  (mode 600).
- `--by` needs `read` on the journal and each cited book; the export is an `access_event` (`export_journal`) in the
  rollback report.
- A `restricted` journal is refused (exit 2). Notes derived from a private journal or a `license: unknown` file (also a file of a book with no `kstd.yaml`, #223) are
  left out (`restricted`, `licence_unknown`). A note on a blocked skill has `text` and `decision` `null` with
  `withheld` (counted), and `note import` refuses it.
- The file holds all text, also with `--train n` or `--ai-input n` (these limit models, not backups): keep it safe.
- Importing it into the same slug gives the same ids and links, each `pending`, with the latest Standing as a claim.
  Import never widens rights: journal AND sources AND the record's `ai_use`.

## 7. Curation

A note starts `pending`. Only a curator with `curate` (and `read` on the phone) changes its Standing, on the CLI with
`KUTUPHANE_CURATOR_DSN` or on the phone. Boundary: [security.md](security.md#curation-boundary).

```sh
KUTUPHANE_CURATOR_DSN=… kutuphane note standing adc-memory@nt_<64 hex> approved --curator user:ayse --reason '…'
KUTUPHANE_CURATOR_DSN=… kutuphane note rollback adc-memory@nt_<64 hex> --curator user:ayse --reason '…'
```

Allowed changes: `pending` → `approved` or `rejected`; `approved` → `retired`; `rejected` or `retired` → `pending`.

`note rollback` (a poisoned note), in one transaction: a root that was ever approved becomes `retired`, a pending
root `rejected`, and derived `approved` or `pending` notes `retired`. Use its report to tell the users and agents:

| Field | Content |
|---|---|
| `root`, `event_seq` | The note and its Standing event. |
| `notes` | Each note: `ref`, `was`, `standing`, `event_seq`, `writers` (`principal`, `on_behalf_of`, `client_id`). |
| `deliveries` | Reads that held the notes: `at`, `action`, `principal`, `on_behalf_of`, `correlation_id`, `memory_seq`, `items`. |
| `answers` | Answers that used them: `id`, `at`, `principal`, `on_behalf_of`, `refs`. |
| `exports` | Exports that held them, as `deliveries`. |

### Expiry of unused evidence (R1)

```sh
KUTUPHANE_CURATOR_DSN=… kutuphane note expire --dry-run   # list only
KUTUPHANE_CURATOR_DSN=… kutuphane note expire             # days: --days, else KUTUPHANE_EVIDENCE_EXPIRY_DAYS, else 90
```

A note's clock is the last of its write, Standing event and `passed` outcome (not other outcomes, not "my words").
An `evidence` note (`finding`, `lesson`, `dead_end`, `test_result`) with an older clock gets a system event (reason
`expired`, `set_by` `system`, one `correlation_id` per run): `pending` → `rejected` (or `retired` if ever approved),
`approved` → `retired`. `rule` notes (`convention`, `decision_proposal`) never expire. A rerun moves nothing;
`note standing … pending` reopens and restarts the clock. Output: `days`, `cutoff`, `dry_run`, `notes` (`ref`, `was`,
`standing`, `event_seq`, `null` in a dry run).

Run it daily from a systemd user timer; keep the env file away from agents:

```ini
# ~/.config/kutuphane/expire.env (mode 600)
KUTUPHANE_CURATOR_DSN=postgresql://kutuphane:<password>@127.0.0.1:55432/kutuphane
PYTHONPATH=<deploy dir>/src
KUTUPHANE_WEBAUTHN_RP_ID=<curator web host name>
KUTUPHANE_WEBAUTHN_ORIGIN=https://<curator web host name>

# ~/.config/systemd/user/kutuphane-expire.service
[Service]
Type=oneshot
WorkingDirectory=<deploy dir>
EnvironmentFile=%h/.config/kutuphane/expire.env
ExecStart=<venv>/bin/python -m kutuphane.cli note expire
UMask=0077

# ~/.config/systemd/user/kutuphane-expire.timer
[Timer]
OnCalendar=daily
Persistent=true
[Install]
WantedBy=timers.target
```

Then `systemctl --user daemon-reload && systemctl --user enable --now kutuphane-expire.timer`; logs:
`journalctl --user -u kutuphane-expire`.

### The queue (#77)

The phone and the CLI show the same risk-ordered queue:

```sh
KUTUPHANE_CURATOR_DSN=… kutuphane curator queue --curator user:ayse [--book adc-memory] [--as-of W] [--cursor C]
```

- Books where the curator holds `curate` and `read` directly, now; `curate` without `read` is in `read_needed`
  ("grant read to curate this book").
- One `same_as` cluster is one group (all members, with Standing); `contradicts` members are in `pairs`. Groups by
  tier, then oldest pending note; members by seq.
- Tiers: 1 a rule whose approval retires an approved rule of the same scope (`supersedes`), or a `contradicts` link
  to an approved note; 2 `decision_proposal`; 3 `convention`; 4 `finding`; 5 `lesson`, `dead_end`; 6 `test_result`.
- The same `watermark` and rights give the same bytes; `next_cursor` pages at that watermark (20 groups; `--limit`).
- Each note shows every part its id covers, "why here", writers, origin, outcomes, recurrence and "proposed again
  after rejection". A readable passage citation has `path`, a 240-character `excerpt` (full text in `/api/note`) and
  a re-index `status`; a link has the full `text`. An unreadable part shows "a passage (note) in a book you cannot
  read" and counts in `hidden_parts`; such a note cannot be approved on the phone.
- Each page is an `access_event` (`curate_view`) for the rollback report.

### On the phone (curator web, D72)

After [install](install.md#curator-web), enroll each curator:

```sh
KUTUPHANE_CURATOR_DSN=… kutuphane curator enroll user:ayse
```

It prints a one-time URL (15 minutes, one passkey); send it privately. Ayşe opens it with Tailscale on, taps
**Create passkey**, then **Sign in with passkey**. Tabs: **To review** (the queue), **My words** and **Packages**.

<img src="img/curator-queue.png" alt="The To review tab on a phone: a finding with its evidence and a warning" width="300">

A card has eight parts: 1. the text (hidden characters as marks such as `⟦U+202E⟧`); 2. the kind, who proposed it
for whom, the date, where it applies and the commit; 3. **Evidence** (**Show passage** opens it); 4. **Options**
with the **Proposed choice**; 5. **Replaces** and **Linked**; 6. a warning line; 7. **Approve**, **Reject**,
**Skip** (no **Approve** with an unreadable part); 8. **Details** (closed): id, kind, scope, class key, commit,
writers, origin, outcomes, "why here". A group card says "3 notes say the same thing" and adds **Approve all** (not
for contradicting members or more than one rule) and **Reject all**; each member keeps its own buttons.

<img src="img/curator-decision.png" alt="A decision proposal with its proposed choice marked" width="300">

The bottom bar counts the choices ("2 approve · 1 reject") and shows **Sign 3 decisions**. It asks **Why?**:
**Correct and useful**, **Wrong**, **Duplicate**, **Not useful now**, or her own words; **Not sure — skip** clears
the choices and signs nothing. **Continue** shows the stored statement and the rules it retires; **Sign with fingerprint**
decides all chosen notes (one reason, one Standing event each). One act: 1–50 notes, at most one rule-role note
approved, never two `contradicts` notes together. Synced passkeys are allowed and recorded.

To send a curator to one note, give the link `<KUTUPHANE_CURATOR_URL>/n/<book>/<nt_id>`. It opens the same card with
**Approve**, **Reject** and **Skip**, after the passkey sign-in. The rules are the same as for the queue: `curate` and
`read` on the book, else the page shows the refusal with the two `grant` commands that fix it. (`/c/<book>/<nt_id>` is
the **My words** page and does not approve.)

<img src="img/curator-sign.png" alt="The sign sheet with the rule that the approval retires" width="300">

```sh
KUTUPHANE_CURATOR_DSN=… kutuphane curator passkeys [user:ayse]     # synced or not, last act; check after each enrollment
KUTUPHANE_CURATOR_DSN=… kutuphane curator revoke-passkey -- <id>   # a lost phone; also ends its sessions
KUTUPHANE_CURATOR_DSN=… kutuphane curator end-sessions user:ayse    # a stolen cookie
KUTUPHANE_CURATOR_DSN=… kutuphane curator cancel-enrollment <en_…>  # a leaked unused code; a used one: revoke its passkey
KUTUPHANE_CURATOR_DSN=… KUTUPHANE_WEBAUTHN_RP_ID=… KUTUPHANE_WEBAUTHN_ORIGIN=… kutuphane curator verify-acts
```

A passkey id can start with `-`. Put `--` before it, as above; without `--`, `revoke-passkey` stops with exit 2.

`verify-acts` checks every stored act offline (challenge, signature with user verification, rows and `retires`
against the statement, and that signed notes still give their id, else `contents`); it exits 1 on a failure. A
note's citations and creation links are part of its id (migration 039): an approval or confirmation counts only while
they match, else the note shows `pending` and the write-path origin. Design:
[security.md](security.md#curator-web-and-passkeys-d72).

### "My words": confirm the origin of a note (D70 R3, R7)

> **Frozen (D78).** "My words" works as described below, but it gets no new work.

The server never stores `human` from a token. A note proposed as `human` or `assisted` gets the write-path origin
with `origin-claim-refused`, and the receipt gets `<KUTUPHANE_CURATOR_URL>/c/<book>/<nt_id>` (also from the MCP tool
`confirm_origin`; no secret, no right). In curator web (or **My words**, `/requests`), the person reads the full text
first, then who typed it (writer and client) and the fields, and signs one choice with **Sign with fingerprint**:

| Choice | Origin | Who may choose it |
|---|---|---|
| "These are my words, verbatim (I wrote or dictated them)." | `human` | only the person the words were entered for: the user that the agent acted for, or the user who wrote (a database key) |
| "A model wrote or reworded this. I reviewed it in substance." | `assisted` | that person, or a curator of the book |

- `read` on the book is needed; otherwise every note gives the same refusal. Nothing is stored before the signature;
  leaving the page stores nothing.
- A request is open `KUTUPHANE_CONFIRM_HOURS` (24) hours; a confirmation does not expire. It never moves to another
  note, also not a successor.
- Readers see the shown origin, with `entered_by` and `confirmed_by` while live; the `origin` filter uses it;
  `write_record.origin` never changes; no Standing or right changes.
- Only the confirmer can withdraw (**Withdraw my confirmation**, R7); no older confirmation comes back, and `as_of`
  queries before it still show it. While live, nobody else can confirm.

### Measures

```sh
KUTUPHANE_CURATOR_DSN=… kutuphane curator report --from 2026-10-01 --to 2026-11-01
```

Read only; `--from` included, `--to` not; UTC.

| Key | Content |
|---|---|
| `curator_time` | `seconds_per_approved_note`: visible time of approving phone acts (first card display to **Continue**, at most 1 hour) ÷ notes approved; also medians per act and per decided note, acts with no time, synced-passkey acts. |
| `pending_after_7_days` | Share of notes written from `--from` to 7 days before `--to` with no Standing event after 7 days, by current tier and book. |
| `decided_by` | Standing events: `people_web`, `people_cli`, `system`, by value. |

## 8. Outcomes and decision export

Agents record outcomes with `record_outcome` (MCP) or `POST /v1/outcomes`; there is no CLI command. A `passed`
outcome restarts the expiry clock; no outcome changes Standing.

```sh
kutuphane decisions export <principal> --out decisions.jsonl [--book <journal>] [--on-behalf-of user:<name>]
```

- `--out` must be new (mode 600). Without `--book`: every readable journal.
- Text, options and choice only with `ai_input` and `train` (`journal create --train y`) and no blocked skill; else
  references, hashes and `withheld`.
- `context.passages` gives each handle `{"status": "current"}`, `{"status": "stale"}` or
  `{"status": "moved", "moved_to": …, "match": "exact"|"overlap"}` (#140).
- Left out: notes with a `restricted` source (`restricted`), and notes derived from a `license: unknown` file
  (#143; `licence_unknown`), which includes a file of a book with no `kstd.yaml` (#223). Set `rights.license` in its
  `kstd.yaml` (add one if the book has none) and publish again to export them.

## 9. Code repositories

A journal can cite code in a bare Git mirror. Kütüphane never fetches.

```sh
kutuphane repo add <journal> <slug> /srv/repos/<name>.git --ref 'refs/heads/*' --by user:admin
kutuphane repo remove <journal> <slug>
```

The absolute path has no symlink and is inside `KUTUPHANE_REPO_ROOTS` (compose mounts `KUTUPHANE_REPO_DIR` read-only
at `/srv/repos`). `--ref` (up to 10) limits which commits can be cited. The mirror has no alternates, `commondir` or
promisor pack, and its `config` only plain `core.*`, `extensions.objectformat` and `remote.*` url/fetch/mirror keys.
`repo remove` stops new scopes and citations; old ones verify as `unverifiable`. The server needs git 2.45+. Fetch
yourself, for example `*/15 * * * * git --git-dir=/srv/kutuphane/repos/app.git fetch --prune --quiet` in cron.

## 10. Packages

A package is a signed copy of a book's current version (`export`) or of a folder (`pack`) ([kstd.md](kstd.md)).

```sh
KUTUPHANE_SIGNING_KEY=/path/key.pem kutuphane export <book> --out <book>.pkg [--legal-basis 'eu-gdpr:A6-1-b']
kutuphane pack <folder> --book <book> --key /path/key.pem --out <book>.pkg --sequence <n> \
  --sensitivity normal --egress local_only --protection standard [--title …] [--legal-basis …]
kutuphane receive <book>.pkg
kutuphane imports
KUTUPHANE_CURATOR_DSN=… kutuphane approve-import <id> [<id> …] --by user:admin --sensitivity normal --egress local_only --protection standard
KUTUPHANE_CURATOR_DSN=… kutuphane reject-import <id> [<id> …] --by user:admin --reason '…'
```

- `export` and `pack` refuse content without a `kstd.yaml`: a file with no stated license is `license: unknown`
  (#218). Add a `kstd.yaml` with `rights.license` ([kstd.md](kstd.md)); `kutuphane kstd-init` writes a start.
- `export` needs `--legal-basis` when files are personal data `yes` or `unknown`. It refuses a journal, a
  `restricted` book, and a book with `license: unknown` files (#143, named; set a license such as
  `LicenseRef-InfraMedic-Internal` and publish again).
- `pack` (#161) needs no database. It reads the folder as `ingest` does: it refuses a credential, a bad
  `kstd.yaml` and a control character in a path, and prints the personal-data findings. Then it applies the
  refusals of `export` and writes the same package. The policy flags become `policy_suggestion`. Nothing counts
  the sequence for you: give a `--sequence` higher than every package of this key and book that the receiver
  accepted (for example, your release number). `receive` refuses an older one (`replay`).
- `receive` verifies and quarantines; exit 5 if not `verified`. It adds `personal_data` and, with
  `KUTUPHANE_SKILLSPECTOR_BIN`, `skill_scan` findings.
- `imports` lists the last 50 with verdicts and diff (`added`, `removed`, `changed`), and `submitted_by`,
  `submitted_for`, `submitted_channel` for HTTP and MCP.
- `approve-import` publishes with this policy and indexes like `ingest` (exit 3 if incomplete). With
  `--egress cloud_ok` it refuses unaccepted findings as `ingest` does (`--accept-finding`; approve again).
  `reject-import` keeps the record. Both need the owner credential, and `--by` must hold `curate` on the package's
  book (D85). Without `curate`, `approve-import` refuses before it publishes, records the failure on the import and
  leaves it `verified`: grant `curate`, then run it again. `reject-import` refuses the same way and changes nothing.

### Packages on the phone: approve or reject received packages (D85, S3)

The **Packages** tab (`/packages`) lists the `verified` imports of the books where you hold `curate` and `read`. A
card shows the findings, the changes (added, changed, removed files), who sent the package, the sender's `accepted_by`
if there is one, and the policy to apply (the manifest's `policy_suggestion` is preselected). Choose **Approve** or
**Reject** on one to 50 cards, write one reason for the rejections, check the sheet and sign with your passkey. The
page then says "Signed. It is published within a minute." It publishes nothing itself.

- You may approve a package that has findings, as on the command line: you read them on the card. A passkey cannot
  approve `cloud_ok` egress: the page offers `local_only` and the owner's `approve-import --egress cloud_ok
  --accept-finding …` stays the only way. `restricted` sensitivity is allowed. An agent instruction file (K3) is allowed.
- `kutuphane imports publish-admitted` (the same timer as for use policies, owner credential) applies each signed item
  that still holds. For an approval, in one transaction for the import: it re-verifies the package as `approve-import`
  does (lock, signature, revoked key, newer sequence), checks that the stored manifest (SHA-256 of `MANIFEST.json`),
  book and content id are the signed ones, and that you hold `curate` on the book **now**. Then it publishes with the
  signed policy: `acceptance.kind` `curator_passkey`, `acceptance.by` = you, `package_import.decided_by` = you, and
  `publication.act` names the act. A rejection marks the import `rejected` with your reason and `decided_by` = you.
- An item that no longer holds is not applied: the import stays `verified` and the JSON line says why (`skipped`,
  with the `reason`; [troubleshooting.md](troubleshooting.md)). If you sign two acts for one import, the newest wins.
  An applied item is never applied twice. `kutuphane curator verify-acts` checks `package` acts too: the signature,
  and that each publication that names the act is an approve item of its statement.
- The publisher first verifies each act itself (assertion, statement, signer: the check of `curator verify-acts`), so it
  needs `KUTUPHANE_WEBAUTHN_RP_ID` and `KUTUPHANE_WEBAUTHN_ORIGIN`, the same values as curator web. Without them, or
  for an act that does not verify, no item is applied (`act <seq> does not verify: …`).
- Without the timer nothing is published: the act waits. See the timer below.

Several imports on the command line: `approve-import <id> <id> …` and `reject-import <id> <id> …` run in one
transaction, all or nothing; each approval is `operator_cli` by `--by`. With several ids, `--accept-finding` is refused
(approve that package alone). A failure rolls back all of them, including the failure record that a single id leaves on the import.

### Use policies: publish an attested package without a per-package act (D85, S2)

A curator can decide once that a book may be published from one trusted key when the sender vouches for each package.
The sender (for example InfraMedic) records that a person of its own accepted the content, and signs it in the
manifest field `accepted_by` ([Package format](#package-format-197)). A **use policy** is the book's rule for this
key: who may attest, and the book policy to apply.

```sh
export KUTUPHANE_CURATOR_DSN=…
kutuphane use-policy add <book> --key <fingerprint> --attester user:im. [--attester user:ops-] \
  --sensitivity normal --egress local_only --protection standard --by user:<curator>
kutuphane use-policy list [<book>]
kutuphane use-policy revoke <id> --by user:<curator>
kutuphane imports publish-admitted [--dry-run]
```

- (`publish-admitted` also applies the passkey approvals of the Packages tab, first: [Packages on the phone](#packages-on-the-phone-approve-or-reject-received-packages-d85-s3).) All four need the owner credential. `--by` must hold `curate` on the book. `add` prints the policy `id`. It refuses
  `restricted` sensitivity and `cloud_ok` egress, a key that is not trusted (or is revoked), and an attester that is
  not `user:<start of a name>` (`user:` alone and `agent:` are refused). A book and key have one active policy;
  `revoke` it before you add another. A revocation affects later publications only: a version that the policy
  admitted stays published.
- `publish-admitted` looks at each `verified` import. It publishes the ones that pass **all** of these, and leaves
  the rest `verified` for a person (`approve-import` always works):
  1. an active use policy for the book and the signing key (the key is not revoked);
  2. `accepted_by.principal` starts with one of the policy's attesters (an **unattended** policy has no attesters and
     skips this step; see below);
  3. `receive` found nothing: no personal data, no credential, no SkillSpector finding, no instruction-like text;
  4. the package has a `kstd.yaml` and no file has `license: unknown` (a license that is not stated counts as
     `unknown`, so a package without `kstd.yaml` always waits for a person);
  5. no file is an agent instruction (K3, [Agent instructions](#agent-instructions-k3));
  6. under every use policy, attested or unattended (#246): the manifest has a `policy_suggestion` that says `normal` and `local_only`.
     A `restricted` or `cloud_ok` suggestion, a missing or `null` one, and one that is not an object all leave the
     package `verified` for a person (`receive` does not require the field, so such a package can be verified). The
     receiver's policy is still the use policy's;
  7. the book policy is still the policy of the use policy. If a person published the book with another policy,
     the admission stops until a person approves a package, or the book has the policy of the use policy again. A
     book that does not exist yet gets the policy of the use policy.
- It re-verifies the package in the same transaction as `approve-import` (lock, signature, revoked key, newer
  sequence), then publishes with the policy's book policy. The version shows `acceptance.kind`
  `consumer_attested` and `acceptance.by` = the attester. `package_import.decided_by` is `policy:<id>`. It indexes as
  `approve-import` does (exit 3 if the index is incomplete).
- **Unattended policy (#235).** For a producer that has no person to attest (for example a feed such as Radar),
  `use-policy add <book> --key <fingerprint> --unattended --sensitivity normal --egress local_only --protection standard
  --by user:<curator>` sets a policy with no attester (`--unattended` and `--attester` exclude each other; one is
  required). The rule is the same except step 2: a clean package of that key is published with no person and no
  attestation; `accepted_by` in the manifest, if any, is ignored for the kind. The version shows `acceptance.kind`
  `policy` and `acceptance.by` `policy:<id>`; `approved_by` is `policy:<id>` and `decided_by` is `policy:<id>`. `use-policy
  list` shows `unattended`. It records a standing decision of the curator who set it, never a person's act on that
  package. The same limits hold: a package with a finding, without a `kstd.yaml`, with `license: unknown`, with an agent
  instruction file, or that suggests a `restricted` or `cloud_ok` book, and any package after a person changed the book
  policy, always waits for a person; the policy never publishes it. An
  attested policy still gives `consumer_attested`. To keep such content out, readers select by kind: see
  [Which read paths show or select the kind](mcp.md#which-read-paths-show-or-select-the-acceptance-kind).
- It prints one JSON line for each import: `published`, `skipped` (with the `reason`) or `rejected` (the package no
  longer verifies). `--dry-run` does all of it and rolls it back (`would_publish`, `would_reject`). It is idempotent.

Run it every minute from a systemd user timer; keep the env file away from agents:

```ini
# ~/.config/kutuphane/publish-admitted.env (mode 600)
KUTUPHANE_CURATOR_DSN=postgresql://kutuphane:<password>@127.0.0.1:55432/kutuphane
PYTHONPATH=<deploy dir>/src

# ~/.config/systemd/user/kutuphane-publish-admitted.service
[Service]
Type=oneshot
WorkingDirectory=<deploy dir>
EnvironmentFile=%h/.config/kutuphane/publish-admitted.env
ExecStart=<venv>/bin/python -m kutuphane.cli imports publish-admitted
UMask=0077

# ~/.config/systemd/user/kutuphane-publish-admitted.timer
[Timer]
OnCalendar=minutely
[Install]
WantedBy=timers.target
```

Then `systemctl --user daemon-reload && systemctl --user enable --now kutuphane-publish-admitted.timer`; logs:
`journalctl --user -u kutuphane-publish-admitted`. Readers can keep only these versions with the `acceptance`
filter ([Scope filters](#scope-filters-g14)). Why a package was skipped: [troubleshooting.md](troubleshooting.md).

#### Publisher service (compose)

In a compose install the `publisher` service does the work of the timer. It is in the profile `publisher`, so it is
off by default. It runs the Core image and, once every `KUTUPHANE_PUBLISH_INTERVAL` seconds (default 60; a positive whole number without a leading zero, else the service stops with exit code 2 and a message), the command
`kutuphane imports publish-admitted`. A run never starts before the last run has ended. The log has one line for each
run (`publisher: run exit=0 seconds=1`) after the JSON lines of the command.

> **Warning: never run the compose publisher and a host timer at the same time.** Two publishers work on the same
> imports and the same owner credential. On a host that has the timer, stop and disable it first:
> `systemctl --user disable --now kutuphane-publish-admitted.timer`. To go back, stop the service
> (`docker compose --profile publisher stop publisher`) before you enable the timer again.

1. Make a credential file outside the checkout, mode 600, for example `/etc/kutuphane/publisher.env` or
   `~/.config/kutuphane/publisher.env`. It has the same content that a timer reads, with the database host of the
   compose network (`postgres`, not `127.0.0.1:55432`):

   ```sh
   KUTUPHANE_CURATOR_DSN=postgresql://kutuphane:<KUTUPHANE_DB_PASSWORD>@postgres:5432/kutuphane
   KUTUPHANE_WEBAUTHN_RP_ID=<same as curator web>
   KUTUPHANE_WEBAUTHN_ORIGIN=<same as curator web>
   ```

   In the full stack you can add the `KUTUPHANE_LLMDAP_*` embeddings settings of Core, so that a published book is
   indexed (the service is on the `gateway` network there). Without them it publishes and does not index. The file
   is never in git and never in the image; do not store it where an agent can read it.
2. Start it: `KUTUPHANE_PUBLISHER_ENV_FILE=/abs/path/publisher.env docker compose --profile publisher up -d publisher`
   (or put the variable in `.env`). Use an absolute path. Without the file the service stops with
   `KUTUPHANE_CURATOR_DSN is not set: put it in the file named by KUTUPHANE_PUBLISHER_ENV_FILE`.
3. Check: `docker compose --profile publisher logs publisher` and `docker compose --profile publisher ps publisher`.

The container is `healthy` while the last successful run is not older than 3 intervals (the loop touches a file in a
`tmpfs`). A run counts as successful with exit code 0, or 3 (every import was handled and an index is incomplete).
Any other exit code (for example a database that does not answer) ends the container with that code and
`restart: unless-stopped` starts it again; the log shows the reason.

### Packages from an application (HTTP and MCP, #139)

An application sends a package with `POST /v1/packages` ([http-api.md](http-api.md#12-packages)) or `submit_package`
([mcp.md](mcp.md#516-submit_package)). Checks are those of `receive`; a person still runs `approve-import`.

1. Make a key once with `kutuphane keygen <key.pem>`; `trust` its public key on the receiving installation. Sign
   each release with `kutuphane pack` (no database) or `export`.
2. Grant `propose` on the target book: `kutuphane grant book:<book> propose agent:<client>`. Without it: `403`,
   nothing stored. A journal target: `400`.
3. The signing key is the issuer (D74); origins come from the signed `kstd.yaml`; the caller is only recorded
   (`submitted_by`, D70).

```sh
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/x-tar" \
  --data-binary @runbooks.pkg "$KUTUPHANE_PUBLIC_URL/v1/packages"
```

The response has the import `id` and `status` (`received`, `findings`, or `refused` with `reasons`);
`GET /v1/packages/<id>` repeats it (`approved` later). Run state (saga outcomes, task results) is not a book: use
`record_outcome` or a journal.

### Package format (#197)

`kutuphane-package/1` is a supported contract. A sender that cannot run `kutuphane pack` (for example an offline
appliance with no Kütüphane code) can write the package itself. `receive` checks the signature, the files, the
`content_id`, the `kstd.yaml`, the origin lists and the sequence again, and reads and scans each file as `ingest`
does. A package that breaks a rule is refused, not published.

The package is an uncompressed tar (`application/x-tar`) of regular files only:

| Member | Content |
|---|---|
| `MANIFEST.json` | The manifest in canonical JSON. |
| `MANIFEST.sig` | The Ed25519 signature of the exact bytes of `MANIFEST.json`, in base64 (standard alphabet, with padding). |
| `content/<path>` | One member for each file of the manifest, with its bytes. There is no other member. |

Canonical JSON: UTF-8, keys sorted, no spaces, non-ASCII characters not escaped. In Python:
`json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")`. `receive` refuses a
manifest that is not in this form.

| Field | Type | Value |
|---|---|---|
| `format` | string | `kutuphane-package/1` |
| `issuer` | string | `ed25519:` and the SHA-256 hex of the raw 32-byte public key. The receiver must `trust` this key. |
| `book` | string | The target book slug (`a-z`, `0-9`, `-`; at most 63 characters; it starts with a letter or a digit). |
| `title` | string | The book title. |
| `sequence` | integer | 1 to 2^63−1. Higher than every package of this key and book that the receiver accepted. |
| `created_at` | integer | Unix time in seconds. |
| `content_id` | string | See below. |
| `files` | list | `{"path", "sha256", "size"}` for each file, sorted by `path`; `sha256` in lowercase hex. |
| `policy_suggestion` | object | `{"v": 1, "sensitivity", "egress", "protection"}`. Advice only: `approve-import` applies the receiver's policy. |
| `legal_basis` | list of strings | Only when a file is personal data `yes` or `unknown`: the DPV codes of `--legal-basis`. |
| `ai_generated`, `reviewed`, `tool_made`, `human_confirmed` | | The origin lists. Only with a `kstd.yaml`; see below. |
| `accepted_by` | object | Optional (D85). `{"principal": "user:<name>", "at": "<UTC time, RFC 3339, ends in Z>", "record": "<1 to 200 printable characters>"}`, exactly these three keys. `principal` is the person at the sender who accepted the content; `record` names the sender's own record of that act (for InfraMedic `inframedic:<installation id>:audit:<seq_key>`). It is a manifest field, not part of `content_id`; the signature of the manifest binds it to the `content_id`. `receive` refuses a malformed one. See [use policies](#use-policies-publish-an-attested-package-without-a-per-package-act-d85-s2). |

A path is relative, POSIX (`/`), in Unicode NFC, and has no empty, `.` or `..` part and no control character.
`kstd.yaml` is a file of the package like the others.

`content_id` is `ct_` and the SHA-256 hex of the canonical JSON of
`{"kind": "content", "v": 1, "body": [[path, sha256], …]}`, with the pairs sorted by path.

The origin lists follow from the enclosed `kstd.yaml`. Without a `kstd.yaml`, leave out all four. With one, take
each file except `kstd.yaml`, its `items` entry (same path), and its origin (`unknown` if it has no entry or no
`origin`). `assisted` without a non-empty `reviewed_by`, and `tool` without `software_agent: {name, version}` (two
non-empty strings), count as `unknown`.

| List | Content |
|---|---|
| `ai_generated` | The sorted paths with origin `model` or `unknown`. Always present (it can be empty). |
| `reviewed` | `{path: reviewed_by}` of the `assisted` files. Always present. |
| `tool_made` | `{path: software_agent}` of the `tool` files. Always present. |
| `human_confirmed` | `{path: {"entered_by": …, "confirmed_by": …}}` of the `human` files with a non-empty `entered_by` or `confirmed_by` (`null` for the other one). Only when there is at least one. |

The sender also obeys the refusals of `export` and `pack`, which `receive` does not check again: no package of a
`restricted` book, no file with `license: unknown`, and a `legal_basis` when a file is personal data `yes` or
`unknown`.

**Check a sender:** pack the same folder with `kutuphane pack` on a host. The `content_id`, the `files` and the
origin lists must be equal (`created_at` and the signature are not). Then `kutuphane receive` must give
`verified`.

### Withdraw a file (#198)

To withdraw a file from a book, send a package (or `ingest` a folder) without it and approve it. Then:

- `search_library`, `ask_library` and `list_files` use only the current version: the file is gone from them.
- A note that cites the file is `stale` ([re-index and note citations](#re-index-and-note-citations)).
- The old version stays. A caller with `read` on the book can still read the file with its old `content_id`
  (`read_document`, `GET /v1/files/{book}/{content_id}/{path}`) and open an old citation handle
  (`open_citation`).

Withdrawing does not erase. For a legal erasure (KVKK art. 7, GDPR art. 17), read the next section.

### Legal erasure (D89, #271)

A person can order the erasure of a file, a version, a note or a stored answer. Kütüphane then replaces the content
with a marker, keeps the ids, hashes, rights, origin and acceptance records, and writes an append-only, signed record
that holds no erased content. **This version has `erase plan` (read only), `erase run` (erases files, versions, notes,
stored answers and received packages), `erase verify` and `erase reapply` (apply the erasures again after a restore
from a backup).** The rules for backups are in **Backup and restore** below.

Only the owner credential runs `erase` (`KUTUPHANE_CURATOR_DSN`). There is no MCP tool, HTTP route or curator page for it.

```bash
export KUTUPHANE_CURATOR_DSN=…
kutuphane erase plan --by user:ayse --digest <sha256>
kutuphane erase plan --by user:ayse --file <book>/<path>@<content_id> --note <book>@nt_<hex> --answer <id>
kutuphane erase verify [--external /safe/place/erasures.jsonl]
kutuphane erase reapply --from /safe/place/erasures.jsonl     # after a restore; see Backup and restore
```

- `--by` is a person (`user:<name>`). `agent:` and `role:` are refused. The person must hold `curate` on **every** book
  that the erasure touches. A file digest can be in many books, and a note derived from a passage lives in its own
  journal. If one of these books lacks the right, the plan is refused with exit code 3, and the refusal does not name
  the book. A `--digest` that no version and no received package lists, and an `--answer` id that does not exist, are
  refused with the same text, so the refusal does not tell whether they exist. Ask the owner to grant `curate` on all of them, or let a person who holds it order the erasure.
- The scopes are: `--digest` (a file digest: every book and version that lists it), `--file` (the digest of one file),
  `--version` (every file digest of a version), `--note` and `--answer`. Each can be repeated.
- `plan` writes nothing and shows no content. It prints counts per table, the digests, the `(book, content_id, path)`
  list, the notes (the named ones, and every note derived from an erased passage or note: see **Notes** below), the
  answers that used the passages, the package imports, and a `plan_digest`: the SHA-256 of the plan.
- `review` lists the notes that only cite or link an erased passage, in the books where `--by` holds `curate`. They
  stay, and the person decides on each. `unresolved` lists what Kütüphane cannot reach or cannot see: reads that
  delivered the files and packages that this installation signed for these books (copies outside the database; counts
  of the touched books only), and two fixed notes: notes in books without `curate` are not listed, and every received
  package that failed verification has no manifest and is not looked up: `run` clears the bytes of all of them. The plan shows nothing about
  books where `--by` lacks `curate`. `warnings` shows a version that is the current one of its book: publish a
  version without the file first.
- `verify` walks the chain of erasure records: each record must link to the one before, give its hash and carry a valid
  signature of the installation key (`KUTUPHANE_SIGNING_KEY`, the key of the packages). It prints `ok` or the first
  `first_bad_seq`, and exits 1 when the chain is broken. Without the key, `verify` stops with an error. If the key is
  lost, `verify --links-only` checks links and hashes only and says that the signatures were not checked.
  The database refuses to change, delete or truncate a record. The owner can switch that off; `verify` then finds a
  record that was changed, one that was removed from the start or the middle, and one that was put in. It cannot find
  that the last records, or all of them, were removed: a chain cut at the end is still a valid chain. Keep a copy of
  the id of the last record outside the database to know (`erase run --append-to` writes it; `verify --external`
  uses it).

#### `erase run`

```bash
export KUTUPHANE_SIGNING_KEY=/path/to/installation-key.pem
kutuphane erase plan --by user:ayse --file <book>/<path>@<content_id>          # read the plan, keep its plan_digest
kutuphane erase run  --by user:ayse --file <book>/<path>@<content_id> --plan <plan_digest> \
    --basis kvkk_m7 --request-ref TICKET-123 --append-to /safe/place/erasures.jsonl
```

- `run` takes the same scope flags as `plan` and the `plan_digest` of that plan. In one transaction, under the erasure
  lock, it computes the plan again. If the digest is not the same (something that the plan lists, or the reads of
  these files that it counts, changed), `run` stops and erases nothing: run `plan` again and check it.
- `--basis` is a fixed code: `kvkk_m7`, `gdpr_17`, `court_order`, `contract` or `other`. `--request-ref` is a ticket
  or file number (letters, digits and `. _ : / # -`, at most 80 characters). It is never a name or free text; the
  database refuses anything else. The record holds no name, no file name and no free text.
- `run` refuses to start without the installation signing key (`KUTUPHANE_SIGNING_KEY`) and while an ask job is
  queued or running (a job that read a passage before the run must not store its answer). `ask_library` also checks its
  passages in the transaction that stores its answer and fails with `not found: erased (er_…)` when a passage was
  erased meanwhile. Run `erase run` again when the jobs have ended.
- **What it deletes:** the file bytes (`blob`), the passage vectors, the vectors of erased notes (`note_vector`), and
  the hashes of the JSONL records.
  **What it redacts** (the row stays, the content goes): passage text and index (`chunk`), the text, search index,
  decision options and choice of an erased note (`note`: its text is `[erased]`, and it can no longer be searched or
  sent to a model), the body of a stored
  answer that used the passages (the question of the asker stays), a received package (it keeps `MANIFEST.json` and
  `MANIFEST.sig`, and a package that waited for approval is rejected), the skill front matter and scan findings of an
  erased `SKILL.md`, and the free note of kept runbook feedback. **Every received package that failed verification
  loses its bytes in every `erase run`, whatever the scope** (the rows, their status, hashes and times stay; the
  original reasons stay and get the marker `erased (er_…)` added; the `findings` and `diff` of the row are cleared,
  because they can quote content; the record holds the hash of each upload). Such a package has no manifest, so no one can say safely which files it holds:
  a package is an archive that anyone can build in any format (nested, compressed, encoded), and a check that looks for
  an erased file can always be passed by a new format. So `run` does not read these packages at all and clears all of
  them that were received before the run (receiving takes the same lock, so none arrives meanwhile). Packages that were
  admitted (they have a manifest) lose only their file members and keep `MANIFEST.json` and `MANIFEST.sig`; one that
  lists none of the erased files is not touched. Every touched row gets the
  `erasure` mark.
- **What stays:** the ids, the content hashes (digest, `nt_…` ids, answer and package hashes), the file names and
  paths in manifests and in the access log, the rights, origin and acceptance records, the question of a stored
  answer, and what a note keeps (see **Notes**). A hash of a short or guessable text can be tested by a guess.
- **The record:** one `erasure` row, chained and signed with the installation key, with one item per digest, answer
  and package. `--append-to FILE` also writes to a JSONL file (created `0600`, flushed to disk) every record of the
  chain that the file does not hold yet, in chain order, under the erasure lock. Keep that file apart from the
  backups: a restore from an old backup needs it to apply the erasure again (`erase reapply`, see **Backup and restore**). If the file could not
  be written, `run` says so (exit 1); run the same command again to write it. The file is opened once, never through a symbolic link, and must be a regular file of the same user that no one else
  can read. A file that is not the start of the chain (a gap, a duplicate, a foreign id, another
  order, a record that differs from the database), is refused and not changed. The file and its folder are flushed to disk on every call.
- **Output and exit codes:** `erasure: er_…`, `status`, `counts`, `vacuum: ok`, and the external copy.
  Never content. Exit 3: `--by` lacks `curate`. Exit 2: a refusal. Exit 1: the vacuum or the external copy failed
  (the erasure itself is committed).
- **The same plan twice** changes nothing: the second run says `already applied; nothing changed`, prints the same
  record, and runs the vacuum again. It needs the same right: `--by` must hold `curate` on every book that the record
  touched. The record keeps a hash of the scope flags; the digest of a plan that was run for one scope is refused for
  another. A new plan for a file that is already erased erases only what is new; if nothing is new, `run` prints
  `already erased by: er_…` and `vacuum: not run` (it checked nothing): to vacuum and check again, run the command of
  that earlier erasure again.
- **Notes:** `--note <journal>@nt_…` names a note. The erasure takes the note whole, and with it every note that
  derives from an erased passage or from an erased note (a `derived_from` link made at creation, directly or through
  other notes): a derived note is erased whole, never edited. The same text in another journal has the same `nt_…`
  id, so it is erased too. `--by` needs `curate` on every journal of these notes; a missing right refuses the plan
  and does not name the journal. A note that only cites or links (`cites`, `about`, `same_as`…) stays, and the plan
  lists it in `review`; its citation shows `erased`. `scope_unknown` lists the notes that stay and could still derive
  from the erased content: no `derived_from` input is recorded and the shown origin is not `human`. It is not proof
  of a derivation, and an empty list is not proof that none exists; only the journals where `--by` holds `curate` are
  looked at. The person decides on `review` and `scope_unknown`; a second plan with `--note` erases the ones that
  they choose. `run` takes the memory write lock first, so no note is written meanwhile and the closure is complete.
  **What a note keeps:** its id and content hash, its links and citations (handles and hashes), its rights, its
  Standing events with their `reason`, its outcomes, the writer and origin records, `class_key`, the scope paths,
  `applies_to` and `observed_commit`, and the passkey acts that signed it. Do not put personal data in these labels.
  **A signed reason stays (limit):** the `reason` that a curator typed is part of the signed statement of the act
  (`curator_challenge.payload`), and editing it would make `curator verify-acts` fail, so `erase run` does not touch it.
  A curator must not quote a note in a reason. `verify-acts` counts the act of an erased note as `erased`, not as a
  problem.
- `verify --external FILE` also reads the external copy. Every record in it must be in the chain, once, in the order of
  the chain, and equal to the record there. If not, `verify` exits 1 with `tail` (records were removed), `order` or
  `content`.

**The vacuum.** After the commit, `run` runs `VACUUM (FULL)` on each table that it changed, outside the transaction.
A plain `VACUUM` is not enough: it frees the rows for reuse and leaves their bytes in the file. `VACUUM (FULL)` writes
the table and its indexes anew, locks the table while it runs, and needs free disk for a copy. Plan the run for a quiet
hour. `run` waits for a transaction that has the table open.

**The planner statistics.** `VACUUM (FULL)` does not touch them, and they can hold values of the erased text: the view
`pg_stats` (`most_common_vals` of `chunk.text`, `most_common_elems` of `chunk.tsv`) shows them to every role that may
read the table, and the catalog `pg_statistic` keeps them in its own file. So after the vacuum, `run` clears the statistics of each changed table and of its indexes and runs `ANALYZE` on
the table, in one transaction (a plain `ANALYZE` keeps the old statistics of a table that is now empty), then runs
`VACUUM (FULL) pg_statistic`, and also
`pg_statistic_ext_data` when a changed table has extended statistics (`CREATE STATISTICS`). A catalog can be rewritten
only by a superuser: with any other role `run` prints `vacuum: unverified` (exit 1); run the same command with the owner
role. The rewrite locks the statistics of the whole database for a moment: the planner reads them when it plans a
query, so queries that start in that moment wait.

`vacuum: ok` is printed only when the statistics step ran and no other session, replication slot or prepared transaction holds a snapshot from
before the erasure or before that statistics transaction: such a snapshot keeps the old row versions, and their bytes, in the files whatever the vacuum does.
If one does, the output says `vacuum: blocked` and exits 1: end that session (or wait for it), then run the same
command again (it runs the vacuum again and changes nothing else). A database role that is not a superuser and not a
member of `pg_read_all_stats` cannot see the sessions of other roles: it gets `vacuum: unverified` (exit 1); grant it
`pg_read_all_stats` and run the command again. If the vacuum fails, the output says `vacuum: failed` and exits 1; run
the same command again, or run `VACUUM (FULL)` by hand on the tables that it names.

**Check the physical result by hand (not part of the tests).** On a scratch copy: run the erasure, `CHECKPOINT`, then
search the data directory for a distinctive string of the erased content (`grep -rl <string> $PGDATA`). Only the
write-ahead log (`pg_wal`) may still hold it. A tested run on PostgreSQL 17 (a short file in two books, `ANALYZE`,
erase) found nothing else; before the statistics step, `pg_statistic` held the text.

**What it cannot reach:** backups and dumps (they keep the content; a restore brings it back); the write-ahead log and
its archives, until the segments are recycled; packages and journal or decision exports that were sent out
earlier; copies that a model provider or an embedder (`cloud_ok` books) received; LLMDAP and its records; the cache of
a consumer; and the file names, paths and hashes that stay. Disk encryption is the answer for the files of a lost
disk.

**There is no rollback.** After the first erasure, do not go back to a version of Kütüphane that does not know the
erasure record (a version from before D89): it serves an empty passage as if it were the text, and `index` embeds it.
That includes a version from before slice S2 (migration 056), which does not refuse a blob, a passage or a note that
re-enters after an erasure. Do not restore a backup from before an erasure without applying the erasure again (below).

#### Erasure in the compose publisher

The `publisher` service runs the owner commands of a compose install, but its root filesystem is read-only and it has
no key. `compose.erasure.yaml` (#287) adds the two things that `erase run` and `erase reapply` need, and nothing else:

- the installation signing key, read-only, at `/run/kutuphane/signing-key.pem` (`KUTUPHANE_SIGNING_KEY` is set to it);
- one writable folder for the external list, at `/var/lib/kutuphane/erasure`.

1. Put the key and the folder outside the checkout, outside the database dumps and outside the backup folder. The
   container user (uid 10001) must own both: the key mode 600, the folder mode 700. With rootless Docker or user
   namespaces, use the host uid that 10001 maps to.
2. In `.env`, set the absolute host paths and add the file to the compose file of your stack (full stack:
   `deploy/compose.full.yaml:compose.erasure.yaml`; with an outside LLMDAP, add `deploy/compose.external-llmdap.yaml`
   before it):

   ```sh
   COMPOSE_FILE=compose.yaml:compose.erasure.yaml
   KUTUPHANE_SIGNING_KEY_FILE=/srv/kutuphane-keys/installation-key.pem
   KUTUPHANE_ERASURE_DIR=/srv/kutuphane-erasure
   ```

   A missing setting stops every compose command with a message that names it. A path that does not exist is an
   error: compose creates no folder.
3. Recreate the publisher: `docker compose --profile publisher up -d publisher`.
4. Run the commands in it, with the list in the mounted folder:

   ```sh
   docker compose --profile publisher exec publisher kutuphane erase run --by user:ayse \
       --file <book>/<path>@<content_id> --plan <plan_digest> --basis kvkk_m7 --request-ref TICKET-123 \
       --append-to /var/lib/kutuphane/erasure/erasures.jsonl
   ```

Without `compose.erasure.yaml` the rendered configuration does not change. Because the settings live in `.env`, an
upgrade that recreates the publisher keeps them.

#### Backup and restore

A backup keeps what was erased after it. A restore brings that content back, so the erasures must be applied again,
and the list of them must live somewhere that the restore does not touch.

- **Keep the external copy** (`erase run --append-to FILE`; in compose, the folder `KUTUPHANE_ERASURE_DIR`) and the
  installation signing key outside the database, outside the backup folder and
  outside the retention of the dumps: on another disk or host, readable only by the owner, and itself backed up
  somewhere that does not keep the erased content (the copy holds ids, hashes and counts, never content). Without it
  a restore cannot be corrected. Check it from time to time: `kutuphane erase verify --external FILE`.
- **Delete dumps that are older than 30 days** (Enes decision 4 of #271, 2026-12-08). Content that was erased stays in
  every dump made before the erasure; the shorter the retention, the sooner the last copy is gone. Count the days
  from the time of the dump. This is a rule for the person who runs the backups: Kütüphane has no backup command and
  deletes no dump.
- **Restore in this order**, and let nobody use the service in between (the restore steps of
  [Backups](#12-backups) start `postgres` alone, then the rest: do 1 to 3 between those two steps):
  1. Restore the dump into the new volume (section 12).
  2. Run the migrations of the release that you run now: `kutuphane migrate` (a no-op when the dump is current). The
     dump may be older than the release, and `erase reapply` needs the erasure tables of this release.
  3. Apply the erasures again, with the owner credential and the installation key:
     `kutuphane erase reapply --from /safe/place/erasures.jsonl`. Always do this step if the installation ever ordered
     an erasure, also when the restored database shows no erasure record (a dump from before the first erasure has none).
     If the external copy is not at hand, do not open the service for traffic.
  4. Check: `kutuphane erase verify --external /safe/place/erasures.jsonl`, and only then start the service for
     traffic.
- **What `reapply` does.** It reads the external copy and walks its chain from the genesis: links, hashes, and the
  signature of the installation key on every record. A broken chain, a changed record, a copy from another
  installation or a copy that does not carry the installation key's signatures is refused. Then the chain in the database
  must be the start of the copy; if the copy is shorter, or holds other records, `reapply` refuses and changes
  nothing (a file that is missing or that ends in a half line is also an error with no change). For each record that the
  database lacks, in order, it does what `run` does for the digests, notes, answers and packages that the record
  names (delete, redact, mark; every received package that failed verification loses its bytes, as in `run`) and
  then stores the record as it is: the same id, hashes and signature, nothing is signed again, so the chain after
  `reapply` equals the original. At the end it runs the vacuum and the statistics step of `run` on every table that an erasure can change and prints
  `re-applied: er_…`, `counts` and `vacuum: …` (exit 1 when the vacuum is not `ok`: run the same command again).
  If nothing is missing it prints `nothing to re-apply`, changes no row, and runs the vacuum again on every table that an
  erasure can change (so a vacuum that failed before can be completed by the same command; exit 1 until it is `ok`).
  The vacuum always covers all of these tables, also when `reapply` applied only some records. It holds the memory write lock and the
  erasure lock like `run`, and runs in one transaction: it applies all missing records or none. It needs
  `KUTUPHANE_CURATOR_DSN` and `KUTUPHANE_SIGNING_KEY` (the same key that signed the records; restore the key from its
  own backup).
- **What Kütüphane cannot guarantee:** dumps that someone keeps elsewhere (a copy on a laptop, an old volume, a cloud
  snapshot); write-ahead-log archives and base backups (they hold the content until you delete them: apply the same
  30-day rule); disk and volume snapshots; packages and journal or decision exports that were sent out before the
  erasure; the cache of a consumer, and the embeddings or text that a `cloud_ok` provider received; the LLMDAP audit
  volume and its chain, which keeps metadata (ids, hashes, times) of requests that touched the erased content. A copy
  that you restore from such a source has the content again until `reapply` runs on it, and the copy itself is outside
  Kütüphane.

The database refuses to commit an erasure item (migration 056) while a row that it covers has no mark: for a digest, every passage of a version that lists it; for a note, an answer or an import, the row with that id. The record and the marks are written in one transaction. The same migration refuses, at its own commit, a blob, a passage or a note that is stored while a record names its digest or id, so a write that raced an erasure fails and can be run again. The owner can switch the checks off; `erase verify` still shows the record.

**How every reader answers an erased item.** Every reader knows an erasure record (a marked row, a digest or an id in
`erasure_item`), so nothing comes back after `erase run`. The rule: a caller who may read the
book is told; any other caller gets the refusal that he got before (nothing leaks).

- `open_citation`, `read_document`, `GET /v1/citation`, `GET /v1/files/…`, a `skill://` read: `404` with the text
  `not found: erased (er_…)`. The prefix `not found` stays. The access log keeps the same text as the reason.
- `list_files`: the entry stays and has `erased: true` and `passages: 0`. `search_library` and `ask_library` never return
  an erased passage (the text and the vector are gone, and the query leaves marked passages out).
- `reopen_answer`, `job_result`: `body: null`, evidence `text: null` with `erased: true`, and `erased: {erasure, at}`.
- `query_notes`, `neighbours`: a redacted note is `retired`, `text: null`, `withheld: "erased"`, `erased: "er_…"`. It is
  never `pending`, not in the curator queue, and a curator act on it is refused. `kutuphane curator verify-acts` does
  not count its signed act as a problem: the output has `erased: <n>` when there is such an act. A note that only
  cites an erased passage stays, and the citation has `erased: "er_…"` next to its `status` (the same key in the curator
  queue and in the decision export). `since` shows an erased note in `left` (`{ref, standing: "retired", seq,
  erased, successor}`), so a consumer can drop its copy of the text. `journal export` and `decisions export` give an
  erased note `text: null`, `withheld: "erased"` and `erased: "er_…"` (the decision export also has no
  `text_sha256`, `options_sha256` or `choice_sha256` for it); `note import` refuses such a record.
- `kutuphane explain`: a model call whose answer was erased and that has no LLMDAP record has `llmdap_status` `erased`,
  and `complete` does not count it as a gap. `erased` lists `{erasure, kind, ref}`. A call with no such erasure stays
  `missing`.
- `export` and `pack`: a current version with an erased file is refused: `N file(s) erased (er_…): publish a version
  without them before export`. Publish a version without the file first.
- Re-entry is refused: `ingest` (`<path>: erased (er_…): its bytes are not accepted`), `receive` (status `rejected`
  with `file <path>: erased (er_…): its bytes are not accepted`; the package bytes are not kept), `note import`
  (`line <n>: erased (er_…): its text is not accepted`) and `propose_note` (see [mcp.md](mcp.md#59-propose_note)).

## 11. Audit and logs

```sh
echo "$TOKEN" | kutuphane whoami
kutuphane explain <correlation_id> --llmdap-export audit.jsonl
kutuphane explain <answer_id> --answer --llmdap-export audit.jsonl
```

`whoami` reads the token from stdin and prints `principal` and `on_behalf_of`. `explain` prints `access`,
`model_calls`, `complete` and `erased` for our id or a caller's id (#156); rows have `correlation_id` and
`caller_correlation_id`. `--llmdap-export` takes `llmdap-audit-export` JSONL; `complete` is `false` when a call has no
LLMDAP record, except a call to a direct provider (`llmdap_status` `direct`: there is none to expect). The database
keeps `access_event`, `model_call`, `answer`, `standing_event`; LLMDAP's signed chain is
in the `llmdap-audit` volume. Logs (full stack, [install.md](install.md#full-stack)):
`docker compose --profile app logs -f core` and `docker compose --profile app logs llmdap ingress`.

### Model calls that are tried again

Core sends a model call again when the failure can pass: HTTP `429`, `502`, `503` or `504`, a connection that was
lost, or a network timeout that came early (#306). This is for answers, query translation, search embeddings, reranking
and note embeddings, through LLMDAP or a direct provider.

- At most 4 attempts, with waits of about 1, 2 and 4 seconds. Core waits longer when the gateway asks for it
  (`Retry-After`). When the connection is refused (the gateway is down), there are 2 attempts.
- All attempts and waits of one call share one limit of 120 seconds, also when the answer comes slowly. When the next
  wait does not fit, the call fails.
- A search or a note has a result also without its model calls (query embedding, translation, reranking, note
  embedding). So each of these calls gets one quick retry only, which ends inside 5 seconds; then the search answers
  with what it has, and `retrieval` says `failed` for the stage. In a background `ask` they get all the attempts.
- Any other status (for example `400`, `401`, `403`), an invalid answer and a refused egress check are final.
- The egress check runs before each attempt, and each attempt is its own `model_call` row. So a call that worked in
  the end can also have rows with an error.
- A background job stays one job. It stops before the next attempt when it was cancelled.
- `GET /v1/health` makes one attempt. Indexing (`ingest`, `index`) has the same rules with 3 attempts and longer waits
  (5 and 10 seconds): a final failure is no longer sent again. No person waits for it, so each of its attempts has the
  120 seconds of a call, as before.

These numbers are fixed; there is no setting.

### Degraded searches and failed model calls (#136)

A failed model stage degrades the search; `retrieval` (`embedding`, `translation`, `rerank`: `ok`, `failed`,
`skipped`; [http-api.md](http-api.md#51-get-v1search)) and `answer.retrieval` say so. `GET /v1/health`
([http-api.md](http-api.md#33-get-v1health)) checks dependencies now. Failed calls and degraded answers, last 24 hours
(an HTTP 200 with an invalid answer is a failed stage, not a failed call):

```sql
SELECT route, model, count(*) AS failed FROM model_call
WHERE at > now() - interval '24 hours'
  AND (error IS NOT NULL OR http_status IS NULL OR http_status >= 400)
GROUP BY route, model ORDER BY failed DESC;

SELECT key AS stage, count(*) AS failed FROM answer, jsonb_each_text(retrieval)
WHERE created_at > now() - interval '24 hours' AND value = 'failed' GROUP BY key;
```

## 12. Backups

There is no backup command. Back up the Postgres database, `.env` (it holds the passwords), the JWKS file and the
mirrors (`KUTUPHANE_REPO_DIR`); in the full stack also the `llmdap-audit` volume and the signing key. The `models`
volume (the model weights of the standalone embedder) needs no backup: `models-fetch` downloads it again, or you
pre-seed it ([install.md](install.md#model-weights-and-offline-install)). Disk encryption is a deployment duty (D48).
The commands show no `-p`: on a host with more than one install, add the project name
([install.md](install.md#shared-host)).

**Back up** (a consistent copy while Core runs; the custom format `-Fc` is compressed and `pg_restore` reads it). The
name has the time to the second and a random suffix, so a backup never gets the name of an earlier one. The dump goes
into `<name>.partial`, and it gets its final name only if `pg_dump` and the readability check both succeed:

```sh
(
set -e
mkdir -p backups
p=$(mktemp backups/kutuphane-$(date +%Y%m%d-%H%M%S)-XXXXXX --suffix=.partial)
docker compose exec -T postgres pg_dump -U kutuphane -Fc kutuphane > "$p"
docker compose exec -T postgres pg_restore --list < "$p" > /dev/null
mv -n "$p" "${p%.partial}.dump"
echo "backup written: ${p%.partial}.dump (not yet tested: see below)"
)
```

If a command fails, the block stops, no `.dump` file is made, and no earlier backup changes; delete the `.partial`
file. `pg_restore --list` reads only the table of contents, so it shows that the file is readable, not that it is
complete: a file that is cut in its data section can still pass it. The real check of a backup is a test restore into a
scratch volume (the restore steps below); do one after the first backup and after each upgrade.

`pg_dump` does not save database roles. The dump has the table grants and row policies, and they name the roles, so
each role that the dump grants to must exist before you restore: `kutuphane_app`, and `kutuphane_curator_web` if you
use curator web (without it, `pg_restore --exit-on-error` stops with `role "kutuphane_curator_web" does not exist`).

**Restore into a new volume.** A restore never deletes the old database: the new database goes into a new volume,
and the old volume stays until you remove it by hand, after you have checked the new one. The volume name comes from
the project name (`<project>_pgdata`; `kutuphane_pgdata` for project `kutuphane`), and a plain `docker volume rm`
ignores `-p`, so the documented flow does not use it. Keep the dump until the check at the end works. To try a dump
first, do the same in a scratch project (`-p kutuphane-t-<name>`, other host ports).

1. Put the settings in the shell, stop the install (this keeps every volume), and choose a new volume name that does
   not exist yet (the `grep` prints nothing):

   ```sh
   set -a; . ./.env; set +a
   docker compose down
   docker volume ls -q | grep -x kutuphane_pgdata_restored
   ```

2. Make `pgdata-restored.yaml` next to `compose.yaml`, and add it to the files that every command uses (for example
   `COMPOSE_FILE=compose.yaml:pgdata-restored.yaml` in `.env`, then load `.env` again):

   ```yaml
   volumes:
     pgdata:
       name: kutuphane_pgdata_restored
   ```

3. Start `postgres` only (a new, empty database `kutuphane`; use the same `KUTUPHANE_DB_PASSWORD` as before), create
   the roles, restore, and apply the role scripts. Do not run `kutuphane migrate`: the dump has the schema of the
   release that made it. For curator web, also do the lines marked `# curator web`. The block is one subshell with
   `set -e`: the first command that fails stops it, so a failed restore never reaches the role scripts. Use the
   name of your dump file:

   ```sh
   (
   set -e
   docker compose up -d --wait postgres
   docker compose exec -T postgres psql -U kutuphane -d kutuphane -v ON_ERROR_STOP=1 \
     -c "CREATE ROLE kutuphane_app LOGIN PASSWORD '${KUTUPHANE_APP_DB_PASSWORD}'"
   docker compose exec -T postgres psql -U kutuphane -d kutuphane -v ON_ERROR_STOP=1 \
     -c "CREATE ROLE kutuphane_curator_web LOGIN PASSWORD '${KUTUPHANE_CURATOR_WEB_DB_PASSWORD}'"   # curator web
   docker compose exec -T postgres pg_restore -U kutuphane -d kutuphane --exit-on-error < kutuphane-2026-11-23.dump
   docker compose exec -T postgres psql -U kutuphane -d kutuphane -v ON_ERROR_STOP=1 < deploy/db-roles.sql
   docker compose exec -T postgres psql -U kutuphane -d kutuphane -v ON_ERROR_STOP=1 < deploy/db-roles-curator.sql   # curator web
   echo "restore ok"
   )
   ```

   If the block stops with an error, do not start the rest. The new volume is half filled: remove it by hand later,
   and for the next try go back to step 1 with another new volume name. Keep the block as it is: after
   `( … ) && …`, the shell ignores `set -e` inside the subshell.
4. Only after `restore ok`, start the rest with the same `-f` and `--profile` options as the install:
   `docker compose up -d`. Check as in [install.md](install.md#upgrade), step 5. Writes after the dump are lost.
   Embeddings and indexes are in the database, so no `kutuphane index` is needed. If an erasure was ever
   ordered on this installation, do not start the rest before you have applied the erasures again: do the steps of
   [Backup and restore](#backup-and-restore) between step 3 and this step. Do not judge this from the restored
   database: a dump from before the first erasure holds no record of it.

The new volume is now your database; keep `pgdata-restored.yaml` in the file list. After you have checked the new
database, remove the old volume by hand (`docker volume ls`, then `docker volume rm <the old name>`): a project name
in `-p` does not change the name that you give to `docker volume rm`.

**Adopt an existing database volume.** To run a new install on a volume that an earlier install made (for example
`kutuphane_pgdata`), use the project name that makes that volume name (`kutuphane` for `kutuphane_pgdata`; an install
from the old light file has `kutuphane-light`), and set `KUTUPHANE_DB_PASSWORD` to the owner password that the
volume was made with: Postgres ignores `POSTGRES_PASSWORD` for an existing data directory. The image
`pgvector/pgvector:0.8.0-pg17` must be the major version (17) that made the data. Start `postgres` only, run the
[migration and the role script](install.md#steps) (step 2, without `CREATE ROLE` if `kutuphane_app` exists), then
start the rest. Test it first on a copy: restore a dump into a scratch project as above.

## Release (maintainers)

A release is a tag `vMAJOR.MINOR.PATCH` (no pre-release, no build metadata, no leading zero). The tag needs a matching
`version` in `pyproject.toml` and a heading `## <tag> (date)` in [changelog.md](changelog.md). On the tag, the `release`
job of `.github/workflows/ci.yml` runs after the tests, pushes `ghcr.io/ekaynac/kutuphane:<tag>` and
`ghcr.io/ekaynac/kutuphane-models:<tag>` (linux/amd64, linux/arm64; no `latest`) and creates the GitHub release with
the changelog section and the image digests. `deploy/release_check.sh` makes the checks.

The job never overwrites. If the release for the tag exists, or only one of the two image tags exists, it stops and a
person decides. If both image tags exist and the release does not (an earlier run failed after the push), run the job
again: it does not rebuild, it reads the digests of the existing images and creates the release.

**First release only: make the packages public.** A package that a workflow pushes to ghcr.io for the first time is
private, and a push does not change that, but the install steps pull the images with no login. After the first release
run, the owner sets both packages (`kutuphane` and `kutuphane-models`) to **Public**: open the package on GitHub,
**Package settings**, **Danger Zone**, **Change visibility**, **Public**. A public package cannot be made private again.
If a package is not linked to the repository, link it in the same settings. The GitHub documentation describes this
change only as an action in the package settings ([Configuring a package's access control and
visibility](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility#configuring-visibility-of-packages-for-your-personal-account));
the job cannot do it with `GITHUB_TOKEN`. Then check it with no login:

```sh
docker logout ghcr.io
IMAGE=ghcr.io/ekaynac/kutuphane MODELS_IMAGE=ghcr.io/ekaynac/kutuphane-models deploy/release_check.sh --public v1.0.0
```

The last step of the release job runs the same check. It cannot fail the run (the release exists by then): it ends
with a warning that names the package that is not public.

## 13. CLI reference

| Section | Commands |
|---|---|
| [1](#1-environment) | `migrate` |
| [2](#2-ingest-a-folder-into-a-book) | `ingest`, `show`, `reindex-map`, `kstd-init`, `kstd-check`, `skill show`, `skill rescan`, `skill clear` |
| [3](#3-indexing) | `index` |
| [4](#4-search-and-ask-from-the-cli) | `search`, `ask`, `reopen`, `read` |
| [5](#5-trust-grants-and-delegations) | `grant`, `revoke`, `delegate`, `undelegate`, `keygen`, `trust`, `untrust`, `dev-keys`, `dev-token` |
| [6](#6-journals) | `journal create`, `journal restrict`, `journal export`, `agent add`, `note import` |
| [7](#7-curation) | `note standing`, `note rollback`, `note expire`, `curator enroll`, `curator passkeys`, `curator revoke-passkey`, `curator end-sessions`, `curator cancel-enrollment`, `curator verify-acts`, `curator queue`, `curator report`, `curator web` ([install](install.md#curator-web)) |
| [8](#8-outcomes-and-decision-export) | `decisions export` |
| [9](#9-code-repositories) | `repo add`, `repo remove` |
| [10](#10-packages) | `export`, `pack`, `receive`, `imports`, `approve-import`, `reject-import`, `erase plan`, `erase run`, `erase verify` |
| [11](#11-audit-and-logs) | `whoami`, `explain` |
