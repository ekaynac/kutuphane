# Changelog

This file lists the changes that users and operators can see, newest first.
Each date has the pull requests (PRs) that were merged on that date.
Rule D75: each feature PR updates the user documentation and adds its entry here.
Internal work (decisions, research, labelling) is in one "Design and research" line for each date.
For the terms, read [concepts.md](concepts.md).

## Unreleased

### Changed: the showcase demo waits when the model is busy (#306)

- The demo sends the model bridge at most 2 calls at the same time. More calls wait in a queue, and the page says so; an
  error shows only when the wait ends.
- The demo now runs Kütüphane v1.2.1. No change to the product. See [demo/web/README.md](../../demo/web/README.md).

## v1.2.1 (2026-12-28)

A patch release for v1.2.0: images `ghcr.io/ekaynac/kutuphane:v1.2.1` and `ghcr.io/ekaynac/kutuphane-models:v1.2.1`. It sends a model call again when the model gateway is busy for a moment. It has no migration, no new setting, no change to the compose files or to `deploy/nginx.conf`, and no breaking change: no tool, route, result key or error text changes. A call that fails can take longer before its error, inside the 120 seconds that a call had before. Upgrade as [install.md](install.md#upgrade) shows. A rollback to v1.2.0 needs no step other than the tag.

### Fixed: a busy model gateway no longer fails a question at once (#306)

- Core now sends a model call again when the failure can pass: HTTP `429`, `502`, `503`, `504` or a lost connection. At
  most 4 attempts with growing waits, `Retry-After` is followed, and all attempts share the limit of 120 seconds that a
  call had before. Before this change, one short `429` failed an `ask`, or made a search worse.
- A refusal (`400`, `401`, `403`, the egress check) is still final. A background job stays one job, and a cancel stops
  it before the next attempt. A call that fails can take longer to give its error.
- A search does not wait long: its optional model calls get one quick retry, which ends inside 5 seconds, and then it
  answers without them, as before.
- Indexing (`ingest`, `index`) already tried again; now it follows `Retry-After` and does not repeat a refusal.
- No new setting, tool, route, error text or migration. See
  [operations.md](operations.md#model-calls-that-are-tried-again).

### New: a demo package for the PoC showcase (#297)

- `demo/` is a small Kütüphane with made-up company data for the internal PoC showcase. It shows each feature on a
  web page: cited answers, the library with acceptance records, the same question as two users, the model call log,
  the agent journal, a signed package, the feed, erasure records, the MCP tools and health. Human acceptance is a
  recorded example; the curator web pages are not part of the demo. The data resets every night.
- The guest of the demo reads only a public book about the company (#305). The internal rules are in a staff book, and
  the demo test tries every read route as the guest.
- The demo uses the released Core image and changes no product behaviour: no new tool, route, setting or migration.
  See [demo/README.md](../../demo/README.md).

## v1.2.0 (2026-12-25)

A minor release for v1.1.1: images `ghcr.io/ekaynac/kutuphane:v1.2.0` and `ghcr.io/ekaynac/kutuphane-models:v1.2.0`. It adds the feed of book publications (`GET /v1/feed`) and keeps `mcp` below 2.4. It has no migration, no new setting, no change to the compose files or to `deploy/nginx.conf`, and no breaking change: no existing tool, route, result key or error text changes. Only the publication time of new publications changes, as the entry below says. Upgrade as [install.md](install.md#upgrade) shows. A rollback to v1.1.1 needs no step other than the tag.

### Fixed: a new install keeps the MCP contract (#299)

- `mcp` is now below 2.4. `mcp` 2.4 changes the MCP contract: `GET /mcp` answers 405 instead of opening the event
  stream. A new install or a new image could get `mcp` 2.4, because the earlier limit was `<3`. The released images
  have `mcp` 2.3.0, so their behaviour does not change.

### New: a feed of book publications (#293)

- `GET /v1/feed` is an Atom feed of the publications of the books that the token may read, oldest first, with no
  file text: the book, the version, who accepted it, and when. Follow the `next` links until a page is empty, keep
  that URL, and poll it with `If-None-Match` (`304` when nothing is new). A book that the token may not read changes
  nothing in the feed. One feed covers at most 25 books; select them with `book` when the token may read more.
  See [http-api.md](http-api.md#74-get-v1feed). This is the first step of the feed and subscription model between
  installations (D90).
- The publication time (`published_at`, `acceptance.at`) of a new publication is now the time when it is written at
  the end of `ingest` or `approve-import`, not the start of its transaction, and it is always later than the book's
  previous publication. The feed cursor keeps the last entry per book, so a feed reader never misses a publication
  that commits later. The times of earlier publications do not change.
- No migration and no new setting. No existing tool, route, result key or error text changes; only the value of the
  publication time of new publications, as above.

## v1.1.1 (2026-12-14)

A patch release for v1.1.0: images `ghcr.io/ekaynac/kutuphane:v1.1.1` and `ghcr.io/ekaynac/kutuphane-models:v1.1.1`. It adds one optional compose file and documentation. It has no migration, no change to Core code, to the existing compose files or to `deploy/nginx.conf`, and no breaking change. Upgrade as [install.md](install.md#upgrade) shows. A rollback to v1.1.0 needs no step other than the tag, and `compose.erasure.yaml` must then be removed from `COMPOSE_FILE`.

### New: erasure in the compose publisher (#287)

- `compose.erasure.yaml` gives the `publisher` service the installation signing key (read-only) and one writable folder for the external list of `erase run --append-to`. Set `KUTUPHANE_SIGNING_KEY_FILE` and `KUTUPHANE_ERASURE_DIR` in `.env` and add the file to `COMPOSE_FILE`. The root filesystem stays read-only. Without the file, the rendered configuration does not change. See [operations.md](operations.md#erasure-in-the-compose-publisher).
- No action for an install that does not erase. No consumer change: no MCP tool, route, result or error text changes.
- Docs: [security.md](security.md) no longer says that this version has no erase command.

## v1.1.0 (2026-12-10)

A minor release for v1.0.2: images `ghcr.io/ekaynac/kutuphane:v1.1.0` and `ghcr.io/ekaynac/kutuphane-models:v1.1.0`. Install and upgrade as [install.md](install.md) shows. It has two additive migrations (055 and 056) and no change to the compose files or `deploy/nginx.conf`. There are no breaking changes.

### New: legal erasure (D89, #271)

- A person with `curate` can now order a legal erasure (KVKK art. 7, GDPR art. 17) with `kutuphane erase plan`, `erase run`, `erase verify` and `erase reapply`. `plan` writes nothing. `run` replaces the bytes of the item with a marker and writes one chained record that carries the signature of the installation key. `verify` checks the chain. `reapply` applies the erasures again after a restore from an older dump. Every reader shows `erased` for an erased item. [SCOPE.md](../../SCOPE.md) v1.2 has one exception to rule C5 for this. The details are in the entries below and in [operations.md](operations.md).
- **Action (migrations):** migrations 055 and 056 are additive (a new append-only erasure record, nullable `erasure` marker columns, and a check at commit). Run `kutuphane migrate` in the Core image before the start of the new release, and run `deploy/db-roles.sql` again, as [install.md](install.md#upgrade) shows.
- **Action (before the first erasure):** `erase run` and `erase reapply` need `KUTUPHANE_CURATOR_DSN` and `KUTUPHANE_SIGNING_KEY` (the installation signing key). The vacuum and statistics step needs the database owner role as a superuser; with any other role it prints `vacuum: unverified`. Keep the external JSONL copy of the erasure chain and the signing key outside the database dumps: a restore needs them for `erase reapply`.

### Migration notes for consumers

- Additive only. nöbetçi-mcp, the harness sessions (kutuphane-memory) and InfraMedic need no change. No MCP tool, HTTP route or existing key changes, and the contract snapshot in `tests/contract/` passes.
- New in results: the key `erased` (in `list_files`, in a `left` entry, in a passage citation, in answers and in the exports); the text `not found: erased (er_…)` (the prefix `not found` is the same); `explain` status `erased`; `since` and `left` show erased notes; exports show `withheld: erased`. A consumer that ignores unknown keys needs no change.

### Upgrade and rollback

- Upgrade as [install.md](install.md#upgrade) shows: back up, get the new version, `kutuphane migrate`, start.
- **Rollback to v1.0.x after the first erasure is not supported.** An older Core does not know the erasure marks, and a restore of a backup from before an erasure brings the erased data back; use `kutuphane erase reapply` with the external copy on a v1.1.x release. Before the first erasure the rollback steps in [install.md](install.md#rollback) apply.

### Changes in this release

- Added (#271, D89, slice S5): `kutuphane erase reapply --from <external jsonl>` (needs `KUTUPHANE_CURATOR_DSN` and `KUTUPHANE_SIGNING_KEY`) applies the erasures again after a restore from a dump that is older than some of them. It walks the chain of the external copy (links, hashes, signatures of the installation key) and refuses a broken, changed or foreign copy, a copy that ends before the database chain, and a database chain that is not the start of the copy; for each missing record it deletes, redacts and marks as `erase run` does (also the bytes of every received package that failed verification), stores the record as it is (same id, hashes and signature; nothing is signed again), and runs the vacuum and statistics step. It runs in one transaction under the memory write lock and the erasure lock; nothing missing prints `nothing to re-apply`. The new section "Backup and restore" of [operations.md](operations.md#backup-and-restore) gives the rules: keep the external copy outside the database and the dumps, delete dumps older than 30 days, restore in the order dump, migrations, `erase reapply`, `erase verify --external`, before the service takes traffic; what Kütüphane cannot guarantee; and no rollback to a version from before slice S2 after the first erasure. No migration.
- Consumers (slice S5): no change for nöbetçi-mcp, harness sessions (kutuphane-memory) and InfraMedic: a new owner command only; no MCP tool, HTTP route, result shape or error text changes.
- Added (#271, D89, slice S4): `kutuphane erase plan` and `erase run` erase notes. `--note <journal>@nt_…` names a note; the erasure takes it whole, with every note that derives from an erased passage or note (a `derived_from` link made at creation, directly or through other notes) and the same text in another journal. A note that only cites stays; the plan lists it in `review`, and its citation shows `erased`. The plan also has `scope_unknown` (notes that stay, have no recorded `derived_from` input and are not `human`) and the count `note_vector`. `run` redacts the text, search index, decision and use flags of each erased note, deletes its vector, keeps its id, links, rights, Standing events and signed acts, and takes the memory write lock first so that the closure is complete. `--by` needs `curate` on every journal that it touches. A signed curator `reason` is not edited (limit, see [operations.md](operations.md#legal-erasure-d89-271)). An erased note leaves through `since` (`left`, with `erased`), and `journal export` and `decisions export` give it `text: null`, `withheld: "erased"` and `erased`. No migration. `erase reapply` and the backup rules come in the next slice.
- Consumers (slice S4): additive only. nöbetçi-mcp, harness sessions (kutuphane-memory) and InfraMedic: new key `erased` in a `left` entry, in a passage citation and in the exports; no key, tool, route or value of `standing` or `status` changes. The kutuphane-memory skill says what to do with an erased `left` entry.
- Fixed (#271, slice S4): `propose_note` checks its passages and linked notes again under the memory write lock, so a write that read a passage before an erasure committed fails with `no such passage` instead of storing a note derived from erased text.
- Added (#271, D89, slice S3): `kutuphane erase run --by user:… --plan <plan_digest> --basis <code> --request-ref <ref> [--append-to <jsonl>]` (the scope flags of `erase plan`; needs `KUTUPHANE_CURATOR_DSN` and `KUTUPHANE_SIGNING_KEY`) erases files, versions, digests, stored answers and received packages. It computes the plan again under the erasure lock and stops if the digest differs; it refuses while an ask job is open; it deletes the file bytes, the passage vectors and the record hashes, and redacts the passage text, answer body, package files (and the bytes of every received package that failed verification, unread), skill front matter and scan findings, and the note of kept runbook feedback; it writes one chained record signed with the installation key (ids and hashes only, no content, no name), optionally also to an external JSONL (`0600`; it gets every record of the chain that it lacks); then it runs `VACUUM (FULL)` on the changed tables, rebuilds their planner statistics (`ANALYZE`, then `VACUUM (FULL) pg_statistic`; these held values of the erased text) and prints `vacuum: ok`. The same plan twice changes nothing. `erase verify --external FILE` finds a cut tail: every record of that copy must be in the chain, in its order. `ask_library` now fails with `not found: erased (er_…)` when a passage was erased between its search and the store of its answer. A plan that lists a note is refused until notes are supported. **This cannot be undone, and it does not reach backups, the write-ahead log or copies that were sent out:** read [operations.md](operations.md#legal-erasure-d89-271) first. No migration, no new tool or route.
- Consumers (slice S3): nöbetçi-mcp, harness sessions (kutuphane-memory) and InfraMedic: no tool, route, result shape or key changes. Readers already show `erased` (slice S2). The only new text is the existing `not found: erased (er_…)` from `ask_library` and `job_result` in the rare race above.
- Added (#271, D89, slice S2): every reader now recognises an erasure, before anything can be erased (`erase run` follows in the next entry). `open_citation`, `read_document`, `GET /v1/files/…` and `skill://` reads answer `404` with `not found: erased (er_…)` to a caller who may read the book; any other caller gets the text that they got before. `list_files` keeps the entry and adds `erased: true` for an erased file. `reopen_answer` and `job_result` give `body: null`, evidence `text: null` with `erased: true`, and `erased: {erasure, at}` for an erased answer. A redacted note shows `retired`, `text: null`, `withheld: "erased"` and `erased` (never `pending`); it is not in the curator queue; `kutuphane curator verify-acts` adds `erased: <n>` when a signed act belongs to such a note. `kutuphane explain` has `llmdap_status` `erased` for a call whose answer was erased, and an `erased` list. `export`, `ingest`, `receive`, `note import` and `propose_note` refuse erased bytes or text (`propose_note`: no write and no embedding; a caller with only `propose` gets the same receipt as before). `link_notes`, `record_outcome` and a creation link of `propose_note` to a redacted note answer `not found`. Search, `vectors index`, passage mapping and the curator queue leave erased passages out. Migration 056 adds a check at commit: a record that names a digest, note, answer or import cannot be committed unless the rows it covers carry its mark, so a reader that follows the mark and a reader that follows the record always agree and a write that raced an erasure (a blob, a passage or a note of erased content) fails at its own commit (run `kutuphane migrate`; no new column). No new MCP tool, HTTP route or page: the new keys and the new text are additive.
- Consumers: nöbetçi-mcp, harness sessions (kutuphane-memory) and InfraMedic: no existing key, error prefix, tool or route changes. New: the keys `erased` (above), the text `not found: erased (er_…)` (the prefix `not found` is the same), `llmdap_status` `erased` and a new `reasons` text of a refused package.
- Added (#271, D89): `kutuphane erase plan` shows what a legal erasure would remove (counts, digests, ids, `(book, version, path)`, `review` and `unresolved` lists, a plan digest) and writes nothing; `kutuphane erase verify` checks the chain of erasure records. Both need `KUTUPHANE_CURATOR_DSN`; `--by` must be a person with `curate` on every book the erasure touches. Migration 055 adds the append-only erasure record and nullable `erasure` marker columns; after `kutuphane migrate`, run `deploy/db-roles.sql` again. `erase run` (next entry) erases.
- Design and research: decision D89 (#271) plans legal erasure (KVKK art. 7, GDPR art. 17): a person may order it with `kutuphane erase`, and it replaces the bytes of an item with a marker. SCOPE.md is v1.2: C5 has this one exception.
- Consumers: no change for nöbetçi-mcp, harness sessions (kutuphane-memory) and InfraMedic: no MCP tool, HTTP route, result shape or error text changes.

## v1.0.2 (2026-11-27)

A patch release for v1.0.1: images `ghcr.io/ekaynac/kutuphane:v1.0.2` and `ghcr.io/ekaynac/kutuphane-models:v1.0.2`. Install and upgrade as [install.md](install.md) shows; this release has no migration and no change to the compose files or `deploy/nginx.conf`.

- Fixed (#268): through the release ingress, a large upload to `POST /v1/packages` that Core refuses early (`401` without a valid token, `413` for a body above the package limit) sometimes got an nginx `502 Bad Gateway` instead of Core's own JSON error. Core answered at once and closed the connection while nginx still streamed the body, and the reset destroyed the answer. Now Core reads and drops the rest of the body of this route before it sends the answer (up to 300 MiB, the ingress limit of the route; nothing is stored or kept in memory), so the client always gets Core's refusal. The drain has a total budget of 60 seconds: a client that sends slower than 5 MiB/s gets the refusal with `Connection: close` when the budget ends, and its connection may be reset. The ingress configuration is unchanged. `deploy/ingress_refusal_probe.py` checks it against a running ingress (no `502` in 50 repeats). A client that sends `Expect: 100-continue` still gets the refusal at once, without sending the body.
- Consumers: no change for nöbetçi-mcp, harness sessions (kutuphane-memory) and InfraMedic: no MCP tool, HTTP route, result shape or error text changes.

## v1.0.1 (2026-11-27)

A patch release for v1.0.0: images `ghcr.io/ekaynac/kutuphane:v1.0.1` and `ghcr.io/ekaynac/kutuphane-models:v1.0.1`. Install and upgrade as [install.md](install.md) shows; this release has no migration.

- Fixed: the release ingress (`deploy/nginx.conf`, both compose files) limited every request body to 1 MiB, so a package or an MCP call over 1 MiB got an nginx `413` and never reached Core's own limit and error. Now the limit is 8 MiB on every route (above the 4 MiB limit of the MCP transport) and 300 MiB on `POST /v1/packages` (above the base64 size of `MAX_PACKAGE_BYTES`, 200 MiB source + 1 MiB); the upload is streamed, not buffered on the ingress. Core's limits and error texts are unchanged. A test fails when the ingress limit is below Core's.
- **Action:** an install that mounts its own copy of `deploy/nginx.conf` must copy the new limits.
- Fixed (documentation, #266): [install.md](install.md) now says to make the development JWKS keys before the first start, with `--user` so the files belong to the user that runs Core, and to label a pre-seeded `models` volume with the compose project and volume labels so compose accepts it.
- Consumers: no change for nöbetçi-mcp, harness sessions (kutuphane-memory) and InfraMedic: no MCP tool, HTTP route, result shape or error text changes.

## v1.0.0 (2026-11-27)

This is the first release of Kütüphane. Install it from the release images `ghcr.io/ekaynac/kutuphane:v1.0.0` and `ghcr.io/ekaynac/kutuphane-models:v1.0.0` (linux/amd64 and linux/arm64): check out the tag `v1.0.0`, set `KUTUPHANE_VERSION=v1.0.0` and follow [install.md](install.md). There is no `latest` tag. Build from source only for development.

### Breaking changes for installers

- **Action:** both compose files need `KUTUPHANE_VERSION` (the release tag, for example `v1.0.0`). Compose stops with `set KUTUPHANE_VERSION to a release tag` when it is empty. Use a checkout of the same tag.
- **Action:** Docker Compose 2.24.4 or later is required.
- **Action:** the standalone `compose.yaml` now runs a bundled embedder and reranker (the models image). The first start downloads about 4.5 GB of model files once into a volume. For an install with no models, add `compose.nomodels.yaml` as [install.md](install.md) shows; search is then full text only.
- **Action:** the compose service `publisher` (profile `publisher`) and the host timer `kutuphane-publish-admitted` do the same job. Run only one of them: on a host that has the timer, stop and disable it before you start the service.
- Nothing runs a migration at start. Run `kutuphane migrate` in the Core image before the first start and before each upgrade; Core refuses to start while a migration is pending. Migrations go forward only (see the rollback steps in [install.md](install.md)).

### Migration notes for consumers

- No change for nöbetçi-mcp, the harness sessions (kutuphane-memory) and InfraMedic: the MCP tools, the HTTP routes, the result shapes and the error texts are the same as in the snapshot in `tests/contract/`, which passes on this release.
- New in results: the acceptance kind `policy` (an unattended use policy published the package; see "Unattended use policy" below). A consumer that lists the acceptance kinds must accept `policy`; one that ignores unknown kinds needs no change.

### Attested use policies apply the policy suggestion rule (#246)

- Fixed (#246): under an **attested** use policy, `publish-admitted` ignored the manifest's `policy_suggestion`, so a package that the sender marked `restricted` or `cloud_ok` was published as `normal` / `local_only`. The rule that #235 set for unattended policies now holds for every use policy: a suggestion that is not `normal` with `local_only`, and a missing, `null` or malformed one, leaves the package `verified` with the reason, and a person decides. The reason text is the same. No live package changes (all suggest `normal` / `local_only`).
- **Action:** a sender whose packages are published under a use policy must put `policy_suggestion` with `sensitivity` `normal` and `egress` `local_only` in the manifest; otherwise the package waits for a person.

### Install, upgrade, rollback, backup and restore docs (#242)

- Changed (documentation only; no code, compose file or setting changes): [install.md](install.md) now has the first install of a release step by step (`.env` from `.env.example`, `KUTUPHANE_VERSION`, database role, `kutuphane migrate` in the Core image, first start with the one-time 4.5 GB model download, checks, first owner steps), the variants (no models, another embedder, an answer model, an outside LLMDAP), an upgrade with its migration step, and a rollback. No release exists yet: until the first one, build from source with `KUTUPHANE_VERSION=dev` and `compose.build.yaml`. Nothing runs a migration at start; Core refuses to start while one is pending. [operations.md](operations.md#12-backups) has `pg_dump -Fc` and `pg_restore` into a fresh volume, and how to adopt an existing `kutuphane_pgdata` volume. The `models` volume needs no backup. The offline pre-seed now says to copy the pinned snapshots with their blobs (`cp -rL`), because a plain copy can leave links that point to nothing.
- **Action:** an older release ignores `KUTUPHANE_*_PROVIDER` and starts without models (full text search only), so read the release notes before an upgrade and before a rollback. Migrations go forward only: a rollback to an older release needs a backup from before the upgrade, unless the release notes say that the older release works with the newer schema.
- **Action:** both compose files set `name: kutuphane`. On a host that already runs a Kütüphane install, give every other install, development run or test run its own project name (`-p` or `COMPOSE_PROJECT_NAME`) and other host ports; without them the command joins the running install and can recreate its containers ([install.md](install.md#shared-host)).

### LLMDAP as its own compose project (#242)

- Added: `deploy/compose.external-llmdap.yaml` joins the model servers (`embedder`, `spark-chat`, `reranker-gpu`, `model-stub`) to the external network named by `LLMDAP_NETWORK` (default `llmdap`), so an LLMDAP that runs as its own project reaches them by the same names. Add it as a second `-f` file and do not use profile `app` (that profile starts the repo's own `llmdap` service; the override does not change or stop it). The external network must be `internal: true`: model servers must not get an outbound route. LLMDAP's official network is not internal yet (ekaynac/LLMDAP#281), so the file is not used on Spark before that. Set `KUTUPHANE_VERSION` for every compose command with these files ([operations.md](operations.md#llmdap-as-its-own-compose-project-242)). Nothing changes for an install that does not use the file.

### Compose `publisher` service for `publish-admitted` (#242, #254)

- Added: the profile `publisher` (off by default) in `compose.yaml` and `deploy/compose.full.yaml` runs `kutuphane imports publish-admitted` every `KUTUPHANE_PUBLISH_INTERVAL` seconds (default 60; a positive whole number) with the owner credential from the file in `KUTUPHANE_PUBLISHER_ENV_FILE` (outside git and outside the image). One run at a time; a crash restarts the container; it is unhealthy when the last successful run is older than 3 intervals ([operations.md](operations.md#publisher-service-compose), `.env.example`). These two settings are compose settings; Core does not read them. No Core setting, route, error text or code changes.
- **Action:** never run the compose publisher and the host timer at the same time. On a host that has the `kutuphane-publish-admitted` timer, stop and disable it first (`systemctl --user disable --now kutuphane-publish-admitted.timer`). Nothing changes for an install that does not use the profile.

### A contract runner for LLMDAP's CI (#242, #243, #253)

- Added: `deploy/llmdap_contract_ci.sh` runs Kütüphane's LLMDAP contract with only bash and Docker (compose plugin): its own project `kutuphane-contract` with a scratch Postgres, `deploy/model_stub.py` and a small OKF book; the caller attaches the bridge to the network `kutuphane-contract` with the alias `llmdap`. Exit 0 when every check passes, 1 when a check fails, 2 for a setup problem or when another run holds the lock, 3 when teardown failed, 125 when the export command could not be ended ([deploy/llmdap/README.md](../../deploy/llmdap/README.md)). Checked against the LLMDAP 3.0.0 bridge: 11 of 11.
- Fixed: `deploy/llmdap_contract.py` failed on the `(vector, outcome)` result of `vectors.query_vector` (since #136). New optional `--phase calls|verify`, `--audit-export-file`, `--audit-export-status`; without `--phase` it works as before. A damaged audit export gives failed checks with the reason instead of a traceback.

### CI and a consumer contract snapshot (#242, #251)

- Added: GitHub Actions runs both test suites against Postgres with pgvector and builds the image on every pull request and push to `main` (no push to a registry, read-only permissions, actions pinned by commit SHA).
- Added: `tests/contract/` holds a snapshot of what consumers see: the MCP tools (through the real MCP HTTP transport, both protocol eras), every HTTP route and method, the shape of every result, and the error texts by value, from a controlled fixture, with a case matrix that may not shrink. A change to it fails CI; updating the snapshot needs the approval a contract change needs (SCOPE.md: Enes).

### A model stage can call a direct OpenAI-compatible provider (D88, #242)

- New: the answer model (with question translation) and the embedder each have a provider setting, `KUTUPHANE_ANSWER_PROVIDER` and `KUTUPHANE_EMBED_PROVIDER`: `llmdap` (the default, with an unset or empty value; the LLMDAP settings keep their names, defaults and meaning) or `openai`. With `openai`, Core calls `<URL>/v1/chat/completions` or `<URL>/v1/embeddings` with the stage's `…_OPENAI_URL` (base address, no `/v1`), `…_OPENAI_KEY` and `…_OPENAI_CLASS` (`local` or `cloud`), and the model from `KUTUPHANE_ANSWER_MODEL` or `KUTUPHANE_EMBED_MODEL`. The URL, key and class are required and the class has no default: a missing one, an unknown class or an unknown provider value stops the server and the CLI at start-up and names the setting ([operations.md](operations.md#direct-model-providers), [install.md](install.md), [troubleshooting.md](troubleshooting.md)).
- Reranking has the same choice: `KUTUPHANE_RERANK_PROVIDER=openai` with `KUTUPHANE_RERANK_OPENAI_URL`, `_KEY`, `_CLASS` and `KUTUPHANE_RERANK_MODEL` calls `<URL>/v1/rerank`, an endpoint compatible with `POST /v1/rerank` as served by the bundled model server, vLLM or TEI.
- A `cloud` direct provider must use an `https` URL; an `http` URL with class `cloud` stops the server and the CLI at start-up and names the URL setting. `local` may use `http`.
- The rights and egress checks are the same for both providers and run before each call: a passage without `ai_input` is never sent, and a `local_only` book never goes to a `cloud` provider (the call is refused and nothing is sent). Every call is one `model_call` row, with `route` `openai:<host>:<port>` for a direct call. The API key is read from the environment only; it is never logged and never in `model_call` or an error text, and redirects are not followed. The provider gets no `x-llmdap-*` header.
- Changed: `kutuphane explain` gives a direct call `llmdap_status` `direct` (it has no LLMDAP record to expect), so `complete` stays `true` for it. `GET /v1/health` keeps its fields and the meaning of `llmdap` (LLMDAP's own health: only checks that went through LLMDAP count, and with no LLMDAP stage it is `null` as before); a direct provider shows in `embedding`, `rerank` and `chat` only. The server needs `KUTUPHANE_ANSWER_MODEL` with `KUTUPHANE_ANSWER_PROVIDER=openai`, as with `KUTUPHANE_LLMDAP_URL`; with neither, `ask_library` and the job tools are not listed, as before ([security.md](security.md#model-calls-llmdap-or-a-direct-provider)). No change to a tool, route or error text. No compose file sets the new variables.

### Compose runs a release image; `KUTUPHANE_VERSION` (#242)

- Changed: `compose.yaml` and `deploy/compose.full.yaml` start `core` and `curator` from the image `ghcr.io/ekaynac/kutuphane:${KUTUPHANE_VERSION}` and no longer build it. `KUTUPHANE_VERSION` is a new compose setting that you must set in `.env` to a release tag; there is no `latest`. Without it compose stops with `set KUTUPHANE_VERSION to a release tag`. Core does not read it. **Action:** set `KUTUPHANE_VERSION` in `.env` before the next `docker compose up`; to build from your checkout, set `KUTUPHANE_VERSION=dev` and add `compose.build.yaml` (full stack: `deploy/compose.full.build.yaml`) ([install.md](install.md#image-release-or-source), `.env.example`). The volume names do not change, so an existing install keeps its data.
- Added: health checks for `core`, `ingress`, `curator`, `model-stub` and `spark-chat`; `ingress` now starts after `core` is healthy. The `tailscale` sidecar is unchanged. No Core setting, default, route or error text changes; no code change.

### Unattended use policy, acceptance kind `policy` (D85, #235)

- Added: a use policy can be **unattended** (`kutuphane use-policy add <book> --key <fp> --unattended …`, instead of `--attester`; owner credential, `--by` holds `curate`). `imports publish-admitted` then publishes a clean package of that key with no person and no attestation, as `acceptance.kind` `policy` with `acceptance.by` and `decided_by` `policy:<id>`. The Q8 limits are unchanged (no finding, a `kstd.yaml`, no `license: unknown`, no agent instruction file, never `restricted` or `cloud_ok`, book policy unchanged). An attested policy still gives `consumer_attested`. `use-policy list` shows `unattended` ([operations.md](operations.md#use-policies-publish-an-attested-package-without-a-per-package-act-d85-s2), [security.md](security.md)).
- Docs: excluding `policy` content is the consumer's selection, not a server gate. [mcp.md](mcp.md#which-read-paths-show-or-select-the-acceptance-kind) has the table of the read paths that show or select the kind. The S1 entry below said the kind is in "search hits"; it is not: a search hit and a citation in an answer do not show it.
- **Action:** run `kutuphane migrate` (migration 054). Role scripts are unchanged.
- **Action, consumers:** to keep only person-accepted content in `search_library`, `ask_library`, `GET /v1/search` and `POST /v1/ask`, set `acceptance` to `["curator_passkey", "operator_cli", "consumer_attested"]`. For `list_books`, `list_files` and `open_citation`, read `publication.acceptance.kind`; `read_document` shows nothing of it.

### The public install is the light install; LLMDAP only under an agreement (#236)

- Docs: the light install (`compose.yaml`) is the public install and makes no model call. The full stack's LLMDAP bridge is a proprietary component, delivered as a signed release tarball under an LLMDAP agreement; the docs no longer say "build it from the LLMDAP repo" ([install.md](install.md), `deploy/llmdap/README.md`). No setting, image, service or code changes.
- Design and research: D88 in `docs/01`: the standalone compose will run the embedder, Kütüphane may call models through a direct OpenAI-compatible provider as well as LLMDAP, and the answer model stays external. The work is #242.

### open_citation errors name the handle form (#232)

- Changed: every tool that takes a passage handle (`open_citation` and `GET /v1/citation`, citations of `propose_note`, `query_notes` passage references, the curator queue and the decision export) gives `malformed passage handle: expected <book>@ct_…/pf_…/<path>#<n>; copy it from a search_library hit` (before: `malformed passage handle`). In `open_citation` and `GET /v1/citation`, every `404` for a passage handle gives `not found: copy the complete citation handle from a search_library hit, including #<n>` (before: `not found`). The text is the same for a missing number, file, version or profile, so it says nothing about what exists; a book that you may not read still gives `403`. Status codes and the `not found` text of other tools do not change ([mcp.md](mcp.md#52-open_citation), [http-api.md](http-api.md)).

### The R5 gate passed (D87)

- Design and research: the pre-registered T3-R5 A/B (12 pairs, one decision-dependent item, one model) passed the D86 gate: with the library the agent implemented the decision in 12 of 12 cells (0 of 12 without it), with no regression, all control rows, and 59 % fewer input tokens per passed acceptance row. The freeze on new agent-memory features (D80) ends; new memory work starts from an issue under D81, like any other work. D87 in `docs/01`; `docs/23` and the `kutuphane-vision-gate` skill follow. No behavior changes.

### MCP guide: skills that are not served, and frontmatter hints

- Docs: a `SKILL.md` that does not conform to the name and description rules is not served, and `ingest` does not report it. Frontmatter fields go to the client as written; a client may use hints such as `allowed-tools` to skip its permission prompts, so read them before you grant `activate` ([mcp.md](mcp.md)).

### The R5 gate measures the cost per completed task (D86)

- Design and research: the R5 gate (D80) now compares input tokens per passed acceptance row, with and without memory, not total input tokens. Beside it, the cells that follow the decision must not be fewer with memory, and the control rows must not be worse. The current 18 T3 pairs do not open the gate, because the measure was chosen after reading them; the freeze on new agent-memory features ends after a pre-registered T3 rerun passes. D86 in `docs/01`; `docs/23` §4 and the `kutuphane-vision-gate` skill follow. No behavior changes.

### MCP guide: server/discover versions and the light install tool list

- Docs: `server/discover` lists only `2026-07-28` in `supportedVersions`; a 2025-11-25 client negotiates with `initialize`. Without LLMDAP, MCP also leaves out `job_status`, `job_result` and `job_cancel`, not only `ask_library` ([mcp.md](mcp.md)).

### The kutuphane-memory skill: open_citation opens a note (#226)

- Docs: the `kutuphane-memory` skill said that `open_citation` refuses a journal. It opens a note reference (`<journal>@<id>`) with its full text, Standing and `current`, as [mcp.md](mcp.md) says; only `search_library` and `ask_library` refuse a journal.

### Troubleshooting: a wrong token issuer (#195 guide check)

- Docs: `no unique signing key for token` also means that the token's `iss` is not a configured issuer; check the `iss` string before the JWKS ([troubleshooting.md](troubleshooting.md)).

### A note derived from content without kstd.yaml is license unknown (#223)

- Fixed: a book without `kstd.yaml` states no license, which kstd counts as `unknown`, and `export` and `pack` already refuse it (#218). A note that cites a file of such a book now also gets `licence_notice` at write, and is left out of the journal export and the decision export (`licence_unknown` in the summary). Before, only a file with an explicit `license: unknown` did. One rule, `kstd.Rights.license_unknown`; the `kstd.yaml` file itself is not counted. The note is still written.
- **Action:** before you take a journal backup (`journal export`) or a decision export, add a `kstd.yaml` with `rights.license` to each book that your notes cite and that has none, and publish it again; else those notes are left out. Notes written before this change are judged at export time, so they are left out too.

### Notes on stderr for grant and agent add (#221)

- Changed: `kutuphane grant book:<slug> …` prints `note: book <slug> does not exist yet; the grant applies when it is created` on stderr when no book has that slug, and `kutuphane agent add` prints `note: created a new journal <slug>` for each journal it creates. The grant is written as before; stdout and exit codes do not change ([operations.md](operations.md#grants)).

### Export and pack refuse content without a license (#218)

- Fixed: `kutuphane export` and `kutuphane pack` refused only files that say `license: unknown`; content with no `kstd.yaml` passed, although no license is stated (kstd counts that as `unknown`). They now refuse it and name the fix: add a `kstd.yaml` with `rights.license` ([kstd.md](kstd.md)). Core stores and reads nothing differently.
- **Action:** a sender that packs or exports a folder or book without `kstd.yaml` must add one (`kutuphane kstd-init <folder>` writes a start; set `rights.license`). A package with a `kstd.yaml` is unchanged.

### An empty acceptance filter is refused (D85)

- Fixed: `acceptance: []` in `search_library`, `ask_library` or a `POST /v1/ask` body was read as "no filter" and showed every book, so a consumer that computed an empty set of allowed kinds got everything. It is now refused (`acceptance needs at least one kind; leave it out for no filter`; `400` over HTTP; no job is queued) and the MCP schema has `minItems: 1`. Leaving `acceptance` out still means no filter ([mcp.md](mcp.md), [http-api.md](http-api.md)).

### Passkey approval of packages, single and bulk (D85, slice S3)

- Added: the **Packages** tab of curator web. A curator who holds `curate` and `read` on a book sees its `verified`
  imports with the findings, the changes, `submitted_by`, `accepted_by` and the policy suggestion (preselected), chooses
  one to 50, approves or rejects (a reason for a rejection) and signs once with the passkey. The page says "Signed. It
  is published within a minute." Curator web publishes nothing and has no new right: it stores a signed `package` act
  ([operations.md](operations.md#packages-on-the-phone-approve-or-reject-received-packages-d85-s3)).
- Added: `kutuphane imports publish-admitted` (the S2 timer, owner credential) first applies the stored passkey acts. For
  each approval it re-verifies the package as `approve-import` does, checks the signed manifest digest and content id and
  `curate` of the signer now, and publishes with the signed policy as `acceptance.kind` `curator_passkey`
  (`publication.act` names the act; `decided_by` = the signer). A rejection marks the import `rejected`. An item that no
  longer holds is not applied: the import stays `verified` and the JSON line says why
  ([troubleshooting.md](troubleshooting.md)). A passkey cannot approve `cloud_ok` egress; `approve-import
  --accept-finding` stays the only way ([security.md](security.md)).
- Added: `kutuphane approve-import <id> <id> …` and `reject-import <id> <id> …`: several ids in one transaction, all or
  nothing ([#208](https://github.com/ekaynac/kutuphane/issues/208) item 4, closes #196 with the phone approval).
  `--accept-finding` is for one id.
- Added: `kutuphane curator verify-acts` checks `package` acts, and `package_status` `decided_by` is the signer for a
  phone approval ([http-api.md](http-api.md), [mcp.md](mcp.md)).
- **Action:** run `kutuphane migrate` (migration 053: the `package` act, `publication.act`).
- **Action:** re-apply `deploy/db-roles.sql`, then `deploy/db-roles-curator.sql` as the owner (the curator web role now has
  an explicit revoke of every write right on the catalog and on `package_import`).
- **Action:** the `kutuphane-publish-admitted` timer must run (every minute), or a signed approval waits. It needs the
  owner credential, as before, and now also `KUTUPHANE_WEBAUTHN_RP_ID` and `KUTUPHANE_WEBAUTHN_ORIGIN` (the values of
  curator web): it verifies each act's passkey signature before it applies it. Without them no passkey act is applied.

### Use policies and consumer attestation (D85, slice S2)

- Fixed: `publish-admitted` admits a package only while the book's current policy is still the policy of the use
  policy (D85 Q8). Before, it applied the use policy's policy again after a person had published the book as
  `restricted`, `cloud_ok` or with any other policy. A new book still gets the policy of the use policy; a package without `kstd.yaml` is never admitted (no license is stated, so every file is `unknown`); the admission creates and locks the book row first, so a person who creates the same new book at the same time cannot be overwritten.
- Added: a **use policy** per book and trusted signing key. A curator sets who may attest and the book policy
  (`kutuphane use-policy add|list|revoke`, owner credential, `--by` holds `curate`; `restricted` and `cloud_ok` are
  refused). `kutuphane imports publish-admitted [--dry-run]` publishes each `verified` import that has an active policy,
  an `accepted_by` from one of the attesters, no `receive` finding, no `license: unknown` file and no agent instruction
  file; the rest stays `verified` for a person. The version shows `acceptance.kind` `consumer_attested` and
  `acceptance.by` = the attester; `package_status` `decided_by` is `policy:<id>` ([operations.md](operations.md#use-policies-publish-an-attested-package-without-a-per-package-act-d85-s2), [security.md](security.md)).
- Added: the optional manifest field `accepted_by` `{principal, at, record}` of `kutuphane-package/1`. Old packages are
  unchanged; a malformed field refuses the package at `receive` ([operations.md](operations.md#package-format-197)).
- Added: the `acceptance` filter (a list of kinds) of `search_library`, `ask_library`, `GET /v1/search`, `POST /v1/ask`
  and `kutuphane search|ask --acceptance`: only books whose current version was accepted that way. Notes are not filtered
  ([mcp.md](mcp.md#51-search_library), [http-api.md](http-api.md)).
- **Action:** run `kutuphane migrate` (migration 052: `use_policy`, and `publication.use_policy`).
- **Action:** re-apply `deploy/db-roles.sql` as the owner (the app role reads `use_policy` and cannot write it).
- **Action, to use it:** `trust` the sender's key, `use-policy add`, and run `kutuphane imports publish-admitted` from a
  systemd user timer every minute (example in operations.md). Without a policy nothing changes.

### Acceptance record and strict publish gate (D85, slice S1)

- Added: each publication records how it was accepted, `acceptance` (`curator_passkey`, `operator_cli`, `consumer_attested`, `policy` or `none`). A version published now is `operator_cli`; a version from before migration 051 shows `operator_cli` (or `none` when no person was recorded) with `legacy: true` and is never upgraded ([operations.md](operations.md#2-ingest-a-folder-into-a-book)).
- Changed (breaking for readers): `publication.approved_by` is now `publication.acceptance.by`, with `kind`, `at` and `legacy` beside it, in `list_books`, `GET /v1/books`, `list_files`, `open_citation` and `kutuphane show` (not in search hits, #235). A note item's `approved_by` is now `acceptance: {kind, by, at}`: `curator_passkey` (a passkey act) or `operator_cli` (`kutuphane note standing`) for an approved note, `none` otherwise. It is for display; what is current does not change ([mcp.md](mcp.md#518-list_books)).
- Changed: `kutuphane ingest`, `approve-import` and `reject-import` need the owner credential (`KUTUPHANE_CURATOR_DSN`), and `--by` must hold `curate` on the book. Without it the command refuses, publishes nothing and names the `grant` command; an import stays `verified`. For a new book, grant `curate` first, then ingest ([troubleshooting.md](troubleshooting.md)).
- Changed: `deploy/db-roles.sql` takes INSERT, UPDATE and DELETE on `publication` from the app role: Core never publishes, and it cannot set the current version or policy of a book ([security.md](security.md)).
- **Action:** run `kutuphane migrate` (migration 051), then re-apply `deploy/db-roles.sql` as the owner (it also closes the app role's writes to `book.current_content`, `current_profile` and `current_policy`, so it can no longer loosen a book's policy; published content, passages and version documents become read-only for the app role, and a forged policy row can no longer be adopted by a publication).
- **Action:** give `curate` to every person who publishes: `KUTUPHANE_CURATOR_DSN=… kutuphane grant book:<book> curate user:<name>`.
- **Action:** a script that runs `ingest`, `approve-import` or `reject-import` needs `KUTUPHANE_CURATOR_DSN` and a `--by` person who holds `curate`.
- **Action, readers:** replace `publication.approved_by` and the note `approved_by` with `acceptance.by` (`kind`, `at` and, for a version, `legacy` are beside it).

### Vision 1.3: acceptance and use (D85)

- Design and research: principle 2 is now "Acceptance is recorded, never assumed": each item will show who accepted it and how that was proven, and a book decides which kinds make an item usable (default: a person in Kütüphane). D85 in `docs/01`, the decision tree in `../research/2026-11-10-acceptance-grill.md`. No behavior changes in this entry; the slices S1–S3 follow ([#211](https://github.com/ekaynac/kutuphane/pull/211)).

### Consumer fixes from the InfraMedic live test (#208, [#210](https://github.com/ekaynac/kutuphane/pull/210))

- Added: curator web opens one note at `/n/<book>/<nt_id>` with the **Approve**, **Reject** and **Skip** acts. A consumer that lists its pending notes can send the curator there. The checks do not change ([operations.md](operations.md#on-the-phone-curator-web-d72)).
- Added: `GET /v1/packages/{id}` and the MCP tool `package_status` return `decided_by`, the person who approved or rejected the import (`null` until decided) ([http-api.md](http-api.md#122-get-v1packagesid)).
- Changed: the curator web refusal `… does not hold curate and read on book:<book>` now names the two `grant` commands that fix it ([troubleshooting.md](troubleshooting.md)).

### Answer model: nvidia/Qwen3.8-Flash-Next-NVFP4

- Changed: the full-stack answer model is `nvidia/Qwen3.8-Flash-Next-NVFP4` (before: `RadixArk/Qwen3.8-27B-NVFP4`): the compose default of `KUTUPHANE_ANSWER_MODEL` and the `pinnedModel` of the LLMDAP route `chat` in `routes.local.json` ([install.md](install.md#local-models), [#209](https://github.com/ekaynac/kutuphane/pull/209)). Search, vectors and rerank do not change.
- **Action, full stack:** serve the new model on the host's vLLM (port 8000); set `KUTUPHANE_ANSWER_MODEL` where you set it yourself (`.env`, a host `core.env`); then `docker compose … restart llmdap` (it reads the routes file at start) and restart Core.

### README status

- Changed (documentation): the README status names what is built now (`agent add`, the package format contract, the issuer recipe, Core as a host service, the `kutuphane-memory` skill) and what is open (#201, #138, #121/#163, #196); it links `docs/27-agent-skills.md`.

### One call for an agent (#200)

- Added: `kutuphane agent add <name> [--journal] [--shared <journal>]… --curator user:<name>`. It creates each missing journal as a private journal (search and AI input on, train off, `restricted`, `local_only`), gives the agent `propose` + `read` and the curator `curate` + `read` on each, and prints the token step. It needs `KUTUPHANE_CURATOR_DSN`, writes nothing on a refusal, and a second run adds only what is missing ([operations.md](operations.md#one-call-for-an-agent-200), [#205](https://github.com/ekaynac/kutuphane/pull/205)).

### Clearer errors for the owner credential and tool arguments (#200)

- Changed: when `KUTUPHANE_CURATOR_DSN` is not set, a curator command (exit 2) also prints a `hint:` line: it is the database owner role, and its form in a compose install (`postgresql://kutuphane:<KUTUPHANE_DB_PASSWORD in .env>@127.0.0.1:55432/kutuphane`) ([operations.md](operations.md#database-connections)).
- Changed: an MCP tool argument of the wrong type gives one line, one part for each field (`Error executing tool query_notes: book: Input should be a valid list`), not the validation report with the rejected values and a URL. A value that is not allowed names the allowed ones (`sets: unknown value 'all' (one of: current, history, open)`), also over HTTP ([mcp.md](mcp.md#43-errors), [#204](https://github.com/ekaynac/kutuphane/pull/204)).
- Fixed (documentation): a passkey id can start with `-`. Give `kutuphane curator revoke-passkey -- <id>`; without `--` the command stops with exit 2 ([operations.md](operations.md#7-curation)).

### Agent skills (#202, D84)

- Added: the skill `kutuphane-memory` for omp and Claude Code sessions with the `kutuphane` MCP. It says when to read the journals, what to propose with which `kind`, which journal to use, when to record an outcome, and what stays out ([agent-memory.md](agent-memory.md#14-coding-harnesses-the-kutuphane-memory-skill)). **Action (operator):** link it for other projects (the two `ln -s` lines there).
- Changed (developers): `kutuphane-vision-gate` checks consumer compatibility. A PR that changes MCP tools, their results or error texts, grants, journal policy, tokens or the package format has a `Consumer compatibility` section (`.claude/skills/kutuphane-vision-gate/consumers.md`, `CONTRIBUTING.md`) ([#203](https://github.com/ekaynac/kutuphane/pull/203)).

### Package format and file withdrawal (#197, #198, D83)

- Added (documentation): the package format `kutuphane-package/1` is a supported contract: the tar members, the canonical manifest, the `content_id` rule and the origin lists, so a sender with no Kütüphane code can write a package that `receive` accepts ([operations.md](operations.md#package-format-197)).
- Added (documentation): what a withdrawn file does: search and answers use only the current version; the old version stays readable with `read`. Kütüphane cannot erase content in this version ([operations.md](operations.md#withdraw-a-file-198)).
- Design and research: D83 in `docs/01` (#196 deferred, #197, #198, #158) ([#199](https://github.com/ekaynac/kutuphane/pull/199)).

### Single-host orchestrator tokens (#73)

- Added (documentation): an orchestrator on the Kütüphane host with no IdP signs its own short-lived Ed25519 tokens. Kütüphane keeps only its public JWKS in a `KUTUPHANE_OIDC_ISSUERS` entry, with `curate` refused. The recipe gives the token shape, the `whoami` check and the key rotation: Core reads the JWKS only at start ([operations.md](operations.md#a-single-host-orchestrator-without-an-idp), [#195](https://github.com/ekaynac/kutuphane/pull/195)).

### Core as a host user service (#141)

- Added (documentation): a recipe for Core as a systemd user service on the docker host: a detached deploy checkout with its own installed copy (never a development tree), a mode-600 environment file with every host value, `Restart=always`, the check and the upgrade. It names the limits: no compose network limits for Core, and the LLMDAP container address can change ([install.md](install.md#core-as-a-host-user-service), [#194](https://github.com/ekaynac/kutuphane/pull/194)).

### Reranker restart after an engine death (#141)

- Fixed: `reranker-gpu` has `restart: unless-stopped` (before: `on-failure:5`). After an engine death, vLLM exits with code 0, and `on-failure` never restarts an exit code 0: on 2026-11-04 the reranker stayed down for two days, and every search said `"rerank": "failed"`. Also, Docker counts the 5 `on-failure` restarts from the last start by a person, not per crash; on the Spark host the first start used all 5 ([install.md](install.md#reboot-and-restart), [#193](https://github.com/ekaynac/kutuphane/pull/193)).
- **Action, full stack:** make the container again with the new policy: `docker compose … --profile gpu-rerank up -d --no-deps reranker-gpu`.

### Open issues plan (D81, D82)

- Design and research: the D81 gate as the skill `kutuphane-vision-gate`, the plan for the open issues (`../research/2026-11-06-open-issues-plan.md`), D82 in `docs/01` ([#192](https://github.com/ekaynac/kutuphane/pull/192)).

### Package from a folder (#161)

- Added: `kutuphane pack <folder> --book <book> --key <key.pem> --out <file> --sequence <n>` and the policy flags. It signs a folder without a database: the same reader, `kstd.yaml` check and refusals as `ingest` and `export`, and the same package. `receive` and `approve-import` take it as an export ([operations.md](operations.md#10-packages)).
- Changed (internal): `export` and `pack` share one manifest and signing path. The output of `export` does not change.

### Remove the `laya` service; README for vision 1.2

- Removed: the `laya` service, the compose profile `decision-models` and `deploy/laya/`. No Kütüphane code calls Laya after D73. The LLMDAP route `laya` in `deploy/llmdap/config/` stays for other projects that use the shared gateway.
- **Action, full stack:** remove `--profile decision-models` from your commands. Start the live stack with `docker compose -f deploy/compose.full.yaml --env-file .env --profile app --profile local-models start postgres llmdap embedder spark-chat`. To remove a `laya` container that is left over: `docker compose … --remove-orphans`, or `docker rm kutuphane-laya-1`.
- Changed (documentation): the README is shorter and follows vision 1.2 ([index.md](index.md)).

### Astra review #22

- Changed (security): migration 050 refuses any write to the D73 tables, drops `decider_notes()` and `delegation_next()`, and revokes all rights of `kutuphane_decider`. **Action:** `kutuphane migrate`; then you may run `DROP ROLE kutuphane_decider;` ([security.md](security.md#delegated-curate-d73-removed)).
- Fixed: `kutuphane curator verify-acts` checks stored `delegate` and `end_delegation` acts again (before: `no effect check for delegate`). `kutuphane curator report` has `decided_by.delegations` again for stored `model:…` approvals.
- Fixed (security): the journal and decision exports check sensitivity again at the final decision; a book that became `restricted` during the export refuses the whole export.
- Changed: ingest and package import refuse a file path with a control character (before: its passage handles could not be opened).

### Guide cut (W1-6, D80)

- Changed (documentation): the guide is about 31,000 words (before: 57,000). Each page is for one role. Design history now links to `docs/24`, `docs/25`, `docs/research` and `docs/08`. Old changelog entries are one line each, with the PR link. No command, setting, MCP tool, HTTP route or error text was removed.
- Fixed (README quick start): `kutuphane grant … curate user:ayse` now has `KUTUPHANE_CURATOR_DSN`. Without it, the command stops with `KUTUPHANE_CURATOR_DSN is not set (the curator credential)`.

### Refactor wave 2 (W2-2 to W2-5)

- Changed: `open_citation` and `GET /v1/citation` check a passage handle as the note tools do. A malformed handle gets `400` `malformed passage handle` (before: `malformed citation handle`) ([http-api.md](http-api.md)).
- Changed: `kutuphane note rollback` with a malformed `--curator` gives `a curator is a user:` (before: `invalid curator: …`).
- Removed (internal): `llmdap.systemone`, `SYSTEMONE_PATH`, `catalog.whole_profile`, `notes.item_info`. The LLMDAP `systemone` routes stay.

### Two compose files (W1-4)

- Changed: `compose.yaml` is the light install (Postgres, Core, ingress). `deploy/compose.full.yaml` is the full stack, with the profiles `app`, `dev-models`, `decision-models`, `local-models`, `gpu-rerank` and `curator`. `deploy/compose.light.yaml`, `deploy/compose.local-models.yaml`, `deploy/compose.curator.yaml` and `deploy/compose.hosted.yaml` are removed. Container, volume and network names stay ([install.md](install.md#full-stack)).
- **Action, full stack:** put `COMPOSE_FILE=deploy/compose.full.yaml` in `.env`. Give absolute paths in `KUTUPHANE_OIDC_JWKS_FILE` and `KUTUPHANE_REPO_DIR` (a relative path is read from `deploy/`). The defaults are the local models (`routes.local.json`); for other models set the route settings and the new `KUTUPHANE_LLMDAP_ROUTES` (`routes.json` for stub models) in `.env`. `BRIDGE_ROUTES_FILE` has no effect now. Hosted decision model: `KUTUPHANE_LLMDAP_OFFLINE=false` and `KUTUPHANE_LLMDAP_ROUTES=routes.hosted.json`.
- **Action, light install:** put `COMPOSE_PROJECT_NAME=kutuphane-light` in `.env` to keep the volume. `KUTUPHANE_DB_PORT` and `KUTUPHANE_PORT` are removed (ports `55432` and `8080`). A relative JWKS or repo path is read from the repository root.
- Changed: Postgres is always on the internal network `curator-db`, LLMDAP on `outbound`. The next `up` recreates the two containers once; data stays. A missing curator web setting stops only curator web.

### Journal export (R3)

- New: `kutuphane journal export <journal> --out FILE --by <principal>` writes a journal as JSONL for `note import`, with Standing history, writers, outcomes and `ai_use`. A `restricted` journal is refused ([operations.md](operations.md#export-a-journal), [agent-memory.md](agent-memory.md#export-a-journal-backup-git)).
- Changed: `note import` accepts `standing_history`, `writers`, `outcomes`, `ai_use` and `withheld`; `ai_use` only narrows rights; a `withheld` record is refused.

### Expiry of unused evidence and outcome filters (R1, R2)

- New: `kutuphane note expire [--days N] [--dry-run]` (`KUTUPHANE_EVIDENCE_EXPIRY_DAYS`, default 90) expires old `evidence` notes (reason `expired`). Run it from a timer ([operations.md](operations.md#expiry-of-unused-evidence-r1)).
- New: `min_passed` and `exclude_failed` on `query_notes` and `GET /v1/notes` ([mcp.md](mcp.md#512-query_notes)). Migration `049_evidence_expiry.sql`.

### Remove the decider and delegated curate (D73)

- Removed: `kutuphane decider …`, `kutuphane delegation …`, the curator web **Auto-approval** tab (`/delegations`, `GET /api/delegations`, `GET /api/delegations/{id}`), the `delegate` and `end_delegation` acts, `deploy/db-roles-decider.sql`, `deploy/deciders/`, `KUTUPHANE_DECIDER_DSN`, `KUTUPHANE_DECIDER_LLMDAP_KEY`, `KUTUPHANE_DECIDER_BOOKS`, `KUTUPHANE_DELEGATION_MIN_SHADOW`. Only a person approves a note ([security.md](security.md#delegated-curate-d73-removed)).
- Changed: act receipts have no `suggestions` or `sample`; `kutuphane curator report` has no `delegations`.
- **Action:** run `deploy/db-roles-curator.sql` again; stop any `kutuphane decider run` timer; drop the role: `DROP OWNED BY kutuphane_decider; DROP ROLE kutuphane_decider;`.

### Vision 1.2 and "memory is data" (D80)

- Design and research: D80 in `docs/01`, vision 1.2 in `docs/23`; [agent-memory.md](agent-memory.md) §13: notes reach a model only as tool results.

### Astra review #21 fixes

- Fixed: an `overlap` successor must hold the whole old passage text with operators and case; else the citation is `stale`. Curator cards show an `applies_to` bound. Migration `047_note_applies_to.sql` keeps late feedback rows.
- **Action:** migration `048_passage_map_operators.sql`; after `migrate`, run `kutuphane reindex-map <book>` for each book whose passages notes cite.

### `curate` grant in the database; small refactor (wave 1)

- Fixed: the app role cannot insert a `curate` row into `grant_tuple`. **Action:** run `deploy/db-roles.sql` again ([security.md](security.md#curation-boundary)).
- Changed: a malformed curator principal gives `a curator is a user:` (also `kutuphane skill clear`).

### Catalog read and publication facts (#159, #160)

- New: `GET /v1/books` and `list_books`; `GET /v1/books/{book}/files` and `list_files` ([http-api.md](http-api.md#72-get-v1books), [mcp.md](mcp.md#518-list_books)) ([#159](https://github.com/ekaynac/kutuphane/issues/159)).
- New: each publication records `approved_by` and `channel` (`ingest --by`, or `import`). Migration `045_publication_facts.sql` ([#160](https://github.com/ekaynac/kutuphane/issues/160)).

### Identity and trace (#156, #157, #165)

- New: a caller correlation id in `X-Correlation-Id` (MCP `_meta["kutuphane/correlation-id"]`), returned with `X-Caller-Correlation-Id`; malformed is `400` (MCP `-32602`) ([http-api.md](http-api.md#15-correlation-id)).
- New: `KUTUPHANE_OIDC_ISSUERS` for more token issuers ([operations.md](operations.md#more-than-one-token-issuer)).
- Changed: each model call sends `x-llmdap-purpose` ([operations.md](operations.md#a-shared-llmdap-d76)). Migration `046_caller_correlation.sql`; then apply `deploy/db-roles.sql`.

### Agent memory: one Scope context; runbook feedback removed (#164, D78)

- New: `applies_to` on `propose_note` and `POST /v1/notes`; `platform` and `version` in the note query context ([mcp.md](mcp.md#59-propose_note)).
- Removed: `record_runbook_feedback`, `POST /v1/feedback` and `GET /v1/feedback`; use `record_outcome`. MCP and HTTP section numbers moved up one.

### Frozen list and `curate` grant credential (D78, D79)

- Changed: `kutuphane grant … curate …` needs `KUTUPHANE_CURATOR_DSN`; else exit code 2 ([security.md](security.md#curation-boundary)). Role and Time basis are no longer facets ([concepts.md](concepts.md#kinds)).
- Design and research: D78, D79, vision 1.1, kstd draft 0.3.1.

### Note query: folder scope, `refs` and `paths` (#152, #155, #153)

- Fixed: a folder `path` matches a scope glob only when a file below it can match ([#152](https://github.com/ekaynac/kutuphane/issues/152)).
- New: `refs` (1–50 note references, item key `standing_seq`) and `paths` (1–20 context paths) on `query_notes` and `GET /v1/notes` ([mcp.md](mcp.md#512-query_notes)) ([#155](https://github.com/ekaynac/kutuphane/issues/155), [#153](https://github.com/ekaynac/kutuphane/issues/153)).

### Astra review #20 fixes

- Changed: package status gives `diff` only with `read` on the book; `licence_notice` hides unreadable paths (`unreadable`); an `overlap` successor must hold the whole old text.
- **Action:** migration `044_passage_map_overlap.sql`; after `migrate`, run `kutuphane reindex-map <book>`.

### Scope: `applies_to` and the request context (#137, #142, #138)

- New: kstd `applies_to` mapping form `{platform: [...], version: "<range>"}` ([kstd.md](kstd.md#what-kütüphane-does-with-each-field)) ([#137](https://github.com/ekaynac/kutuphane/issues/137)).
- New: `--platform` and `--version` on search and ask (HTTP `platform`, `version`; `context: {platform, version}`); each `item` has `scope`: `unbounded`, `match` or `needs_context` ([operations.md](operations.md#scope-filters-g14)).
- New: one book per scope ([operations.md](operations.md#one-book-per-scope-138)) ([#138](https://github.com/ekaynac/kutuphane/issues/138)). Pilot 2 question 6 measured ([#142](https://github.com/ekaynac/kutuphane/issues/142)).

### Restart policies and the dependency check (#141)

- New: `restart: unless-stopped` on the main services, `restart: on-failure:5` on `reranker-gpu` ([install.md](install.md#reboot-and-restart)). `GET /v1/health` gives `db`, `llmdap`, `embedding`, `rerank`, `chat`, `ok` ([http-api.md](http-api.md#33-get-v1health)) ([#141](https://github.com/ekaynac/kutuphane/issues/141)).

### Retrieval status (#136)

- New: each search and answer has `retrieval: {embedding, translation, rerank}` (`ok`, `failed`, `skipped`); MCP `_meta["kutuphane/retrieval"]`; also in `GET /v1/answers/{id}`. Migration 042 ([mcp.md](mcp.md#45-retrieval-status), [operations.md](operations.md#degraded-searches-and-failed-model-calls-136)) ([#136](https://github.com/ekaynac/kutuphane/issues/136)).

### Notes follow a re-index (#140)

- Fixed: note citations and links follow a re-index through `passage_map` (`exact`, `overlap`, none). Citations have `status`: `current`, `moved` (`moved_to`, `match`) or `stale`; `neighbours` edges have `original` ([operations.md](operations.md#re-index-and-note-citations)) ([#146](https://github.com/ekaynac/kutuphane/pull/146)).
- New: `kutuphane reindex-map <book> [--dry-run]`. **Action:** migration `040_passage_map.sql`; apply the role scripts again, then run `reindex-map` for each book whose passages notes cite.

### Packages over HTTP and MCP; license unknown (#139, #143)

- New: `POST /v1/packages`, `submit_package`, `GET /v1/packages/{id}`, `package_status` (needs `propose`; `413` over the size limit). Migration 041 ([http-api.md](http-api.md#12-packages), [operations.md](operations.md#packages-from-an-application-http-and-mcp-139)) ([#139](https://github.com/ekaynac/kutuphane/issues/139)).
- Changed: `license: unknown` permits derivation with `licence_notice`; `export` refuses such a book ([kstd.md](kstd.md#what-kütüphane-does-with-each-field)) ([#143](https://github.com/ekaynac/kutuphane/issues/143)).

### Curator web in plain words (#135)

- Changed: plain-word tabs, cards, chips and receipts on the phone page; the queue gives `path` and `excerpt` ([operations.md](operations.md#on-the-phone-curator-web-d72)) ([#135](https://github.com/ekaynac/kutuphane/pull/135)).

### kstd-check findings and vector counters (#134)

- Fixed: `kstd-check --deny-names <file>` lists personal-data findings and a count line `personal-data findings: <rule> <n>, … (<files> files)`.
- Changed: `vectors_added` is now `vectors_embedded`; a script must read `vectors_embedded` + `vectors_reused` ([operations.md](operations.md#3-indexing)) ([#134](https://github.com/ekaynac/kutuphane/pull/134)).

### Curator web on the host (#132)

- New: curator web as a host systemd user service behind `tailscale serve` ([install.md](install.md#host-install-with-tailscale-serve)) ([#132](https://github.com/ekaynac/kutuphane/pull/132)).

### GPU reranker (#131; G26)

- New: profile `gpu-rerank`, route `rerank-gpu`; set `KUTUPHANE_LLMDAP_RERANK_ROUTE=rerank-gpu`. Restart LLMDAP once after the upgrade ([install.md](install.md#gpu-reranker)) ([#131](https://github.com/ekaynac/kutuphane/pull/131)).

### Astra review #19 fixes

- Fixed: fixed function search paths; note parts are written only at creation; `quoted_records` are decided with the hits; `approve-import` applies the cloud gate (`--accept-finding`) ([security.md](security.md#curation-boundary)).
- **Action:** migrations `038_function_search_path.sql`, `039_note_parts_at_creation.sql`; apply the role scripts again. Review: [../08-m1-notes.md](../08-m1-notes.md) ([#130](https://github.com/ekaynac/kutuphane/pull/130)).

### Pilot 1 gaps G13, G15 (#129)

- Changed: `ask` citations have `line` and `record`. `KUTUPHANE_OIDC_AUDIENCE` defaults to `kutuphane`; an empty `KUTUPHANE_CONFIRM_HOURS` is 24. `KUTUPHANE_LLMDAP_ROUTE_CLASS` has no default outside compose ([#129](https://github.com/ekaynac/kutuphane/pull/129)).

### Records that a passage repeats (#128)

- New: search hits have `quoted_records`; answers add the record to the evidence ([concepts.md](concepts.md#records-that-a-passage-repeats)). Migration `037_record_value.sql`; apply `deploy/db-roles.sql` ([#128](https://github.com/ekaynac/kutuphane/pull/128)).

### A size budget for agent search results (#121)

- New: `max_chars` (80–4800) on `search_library` and `GET /v1/search`; results have `truncated`. Without LLMDAP, `tools/list` leaves out the ask and job tools. Tool descriptions name the grant ([mcp.md](mcp.md#51-search_library)) ([#127](https://github.com/ekaynac/kutuphane/pull/127)).

### Security review #18 fixes (#125)

- Fixed: handling labels name only readable books (`unnamed_sources`); linear HTML comment cut; skills reads use the served version and log refusals; `skill://` HTML gives `text/plain`; `read_document` checks the whole skill. Migration `033_skill_frontmatter.sql`; apply `deploy/db-roles.sql` ([mcp.md](mcp.md#44-handling-labels-in-_meta)) ([#125](https://github.com/ekaynac/kutuphane/pull/125)).

### Pilot 2 gaps G34, G35 (#124)

- New: `kutuphane kstd-init <copy> --source-repo <repo> [--commit <rev>]` proposes origin from git ([kstd.md](kstd.md#origin-proposals-from-a-source-repository)). Personal-data and fleet-data findings (`--deny-names <file>`, `--accept-finding <path>@sha256:<digest>:<rule>`) ([operations.md](operations.md#personal-data-and-fleet-data-findings)). Migration `032_data_findings.sql` ([#124](https://github.com/ekaynac/kutuphane/pull/124)).

### MCP Skills (SEP-2640) and handling labels (#123)

- New: `skills/list`, `skills/get`, `resources/read` of `skill://…` ([mcp.md](mcp.md#10-skills-sep-2640)); `_meta["kutuphane/handling"]`; `deploy/mcp_probe.py --skill` ([#123](https://github.com/ekaynac/kutuphane/pull/123)).

### Retrieval re-check (#122)

- Fixed: the question translation uses `temperature` 0 (G19) ([../18-pilot-radar.md](../18-pilot-radar.md)) ([#122](https://github.com/ekaynac/kutuphane/pull/122)).

### Security review #17 fixes (#120)

- Fixed: decider sampling is set by the database; a live origin confirmation stays until its confirmer withdraws it; the confirm page checks `read` first. The decider read journals after `kutuphane grant book:<journal> read agent:kutuphane-decider`. Migration `029_curator_review17.sql` (needs `pgcrypto`) ([#120](https://github.com/ekaynac/kutuphane/pull/120)).

### Pilot 2 gaps G27–G33 (#118)

- Changed: markdown chunker version 5 (ingest markdown books again); vectors are copied across profiles; `neighbours` gives `cites` edges (migration `028_note_citation_passage.sql`); a journal in the `book` filter gives `journal: use query_notes …`; answer prompt fixes ([../26-pilot-2.md](../26-pilot-2.md)) ([#118](https://github.com/ekaynac/kutuphane/pull/118)).

### Security review #16 fixes (#116)

- Fixed: a phone rule approval lists `retires`; a revoked passkey ends its sessions. New: `kutuphane curator end-sessions <user>`, `kutuphane curator cancel-enrollment <id>`. Migration `026_curator_review16.sql`; apply `deploy/db-roles-curator.sql` ([#116](https://github.com/ekaynac/kutuphane/pull/116)).

### Origin confirmation, model suggestions and the curator queue (#117)

- New: "my words" confirmation (`confirm_origin`, `GET /v1/notes/{book}/{id}/confirmation`, `KUTUPHANE_CURATOR_URL`) ([mcp.md](mcp.md#515-confirm_origin)). New: the curator queue (`GET /api/queue`, `GET /api/note/{book}/{id}` replace `GET /api/pending`), `kutuphane curator queue --curator user:<name>`, `kutuphane curator report --from D1 --to D2`; item key `approved_by`. New then (removed later, D73): `kutuphane decider run --spec FILE`, `kutuphane decider run|spec`, `kutuphane decider spec`, `kutuphane delegation list|report|agreement|end`. Migrations `024_origin_confirmation.sql`, `025_curate_delegation.sql` ([#117](https://github.com/ekaynac/kutuphane/pull/117)).

### Curator web with passkeys (#115, #113)

- New: curator web; `kutuphane curator enroll|passkeys|revoke-passkey|verify-acts|web`; `deploy/curator_probe.py`; dependency `webauthn` 3.0.1. Migration `023_curator_passkey.sql`; apply `deploy/db-roles.sql` and `deploy/db-roles-curator.sql` ([install.md](install.md#curator-web)) ([#115](https://github.com/ekaynac/kutuphane/pull/115)). Design: [../25-curator-queue-passkey-design.md](../25-curator-queue-passkey-design.md) ([#113](https://github.com/ekaynac/kutuphane/pull/113)).

### Bulk import and private journals (#112)

- New: `kutuphane note import <journal> <file.jsonl> --by <principal>` (CLI only; migration `027_note_import.sql`). Private journals: `--sensitivity restricted --egress local_only`. `kutuphane export` refuses every `restricted` book; `journal create --train y` is refused for one ([#112](https://github.com/ekaynac/kutuphane/pull/112)).

### Light install (#111)

- New: light install without LLMDAP ([install.md](install.md#light-install)). `ask_library` and `POST /v1/ask` give `503` `answers are not available: this install has no model gateway (LLMDAP); search is full text only`. `KUTUPHANE_ANSWER_MODEL` is needed only with `KUTUPHANE_LLMDAP_URL`. `deploy/egress_probe.py --light` ([#111](https://github.com/ekaynac/kutuphane/pull/111)).

### Security fixes, Astra review #15 (#110)

- Fixed: a skill block follows the skill bytes (`carried_from`); notes on a blocked skill are withheld; SkillSpector reports have size limits; `deploy/skillspector/install.sh` uses hash checks (`SKILLSPECTOR_WHEELS=<folder>`). **Action:** migration `022_skill_block_carry.sql`, then run `kutuphane skill rescan` once ([#110](https://github.com/ekaynac/kutuphane/pull/110)).

### Skill scan, SkillSpector (#109)

- New: optional SkillSpector 2.13.1 scan with `KUTUPHANE_SKILLSPECTOR_BIN`; `kutuphane skill show`, `skill rescan`, `skill clear`. Migration `021_skill_scan.sql` ([#109](https://github.com/ekaynac/kutuphane/pull/109)).

### kstd draft 0.3 (#108)

- Changed: `kstd-init` states no `ai_use` term and writes `standard: kstd/0.3`. Untrusted claims warn, not refuse. Error: "ai_use terms take y or n" ([kstd.md](kstd.md)) ([#108](https://github.com/ekaynac/kutuphane/pull/108)).

### Documentation and design

- The guide is in `docs/guide/` ([index.md](index.md)); `README.md` is a short overview (D75). Labelling v5 second reader ([../20-labelling-curation-v5.md](../20-labelling-curation-v5.md)) ([#126](https://github.com/ekaynac/kutuphane/pull/126)).

## 2026-10-27

- Agent memory: `propose_note`, `link_notes`, `query_notes`, `neighbours`, `kutuphane note standing`, `kutuphane repo add`/`repo remove`, `verify_citations`, background `ask_library` with `job_status`, `job_result`, `job_cancel`; two MCP protocol versions; `deploy/mcp_probe.py` ([#101](https://github.com/ekaynac/kutuphane/pull/101)).
- Fixes: cancelled jobs store no answer; `repo add` refuses git grafts ([#102](https://github.com/ekaynac/kutuphane/pull/102)).
- kstd reference rule: `ai_use.search: y` for search; `local_only` covers `cloud:*` ([#103](https://github.com/ekaynac/kutuphane/pull/103)).
- `kutuphane note rollback`, `record_outcome` and `POST /v1/outcomes`, `kutuphane decisions export`, journal `train` right (`kutuphane journal restrict --no-train`), exact issuer check (RFC 9207, PyJWT 2.10.1). Run `kutuphane migrate` and `deploy/db-roles.sql` ([#104](https://github.com/ekaynac/kutuphane/pull/104)).
- `decisions export` drops lost rights; rollback sets a once-approved note to `retired` ([#105](https://github.com/ekaynac/kutuphane/pull/105)).
- Design and research: scope review, vision 1.0, [../24-r1-agent-memory-design.md](../24-r1-agent-memory-design.md), D69–D75 ([#97](https://github.com/ekaynac/kutuphane/pull/97), [#98](https://github.com/ekaynac/kutuphane/pull/98), [#99](https://github.com/ekaynac/kutuphane/pull/99), [#100](https://github.com/ekaynac/kutuphane/pull/100), [#106](https://github.com/ekaynac/kutuphane/pull/106)).

## 2026-10-26

- Indexing: embedding settings checked before publication; exit code 3 on index failure; retry with backoff; vector reuse; `kutuphane index --batch`, `--batch-chars`, `--concurrency` ([#92](https://github.com/ekaynac/kutuphane/pull/92)).
- Search and answers: grouped citations (`[2,3,5]`, `[2-4]`); filters `--book`, `--path`, `--origin`, `--current-only`; answer in the question's language; cross-language rerank; recency ranking; mean answer time 134 s to 63 s ([#94](https://github.com/ekaynac/kutuphane/pull/94)).
- Translated search re-checks rights; query length check; cache byte limit ([#96](https://github.com/ekaynac/kutuphane/pull/96)).
- kstd `rejected` acceptance state ([#90](https://github.com/ekaynac/kutuphane/pull/90)).
- Long passages embed as a 24,000-character prefix ([#66](https://github.com/ekaynac/kutuphane/pull/66)).
- Embedding batch character limit; `kstd-init` and `kstd-check` accept `--accept-finding` ([#65](https://github.com/ekaynac/kutuphane/pull/65)).
- Design and research: Pilot 1 report, labelling v5, D64–D68 ([#60](https://github.com/ekaynac/kutuphane/pull/60), [#61](https://github.com/ekaynac/kutuphane/pull/61), [#62](https://github.com/ekaynac/kutuphane/pull/62), [#63](https://github.com/ekaynac/kutuphane/pull/63), [#64](https://github.com/ekaynac/kutuphane/pull/64), [#82](https://github.com/ekaynac/kutuphane/pull/82), [#83](https://github.com/ekaynac/kutuphane/pull/83), [#84](https://github.com/ekaynac/kutuphane/pull/84), [#85](https://github.com/ekaynac/kutuphane/pull/85), [#86](https://github.com/ekaynac/kutuphane/pull/86), [#87](https://github.com/ekaynac/kutuphane/pull/87), [#88](https://github.com/ekaynac/kutuphane/pull/88), [#89](https://github.com/ekaynac/kutuphane/pull/89), [#91](https://github.com/ekaynac/kutuphane/pull/91), [#95](https://github.com/ekaynac/kutuphane/pull/95)).

## 2026-10-23

- kstd origin `tool` needs `software_agent`; packages list `tool_made` ([#57](https://github.com/ekaynac/kutuphane/pull/57)).
- Stricter tool metadata validation ([#58](https://github.com/ekaynac/kutuphane/pull/58)).
- Design and research: D62, labelling v4 proposers ([#54](https://github.com/ekaynac/kutuphane/pull/54), [#55](https://github.com/ekaynac/kutuphane/pull/55), [#56](https://github.com/ekaynac/kutuphane/pull/56), [#59](https://github.com/ekaynac/kutuphane/pull/59)).

## 2026-10-22

- Code license Apache-2.0, specification CC-BY-4.0 ([#41](https://github.com/ekaynac/kutuphane/pull/41)).
- kstd: `kstd.yaml`, `kutuphane kstd-init`, `kutuphane kstd-check`; `kutuphane export --legal-basis` ([#42](https://github.com/ekaynac/kutuphane/pull/42)).
- No passage text without `ai_input` to MCP callers; duplicate YAML keys refused; SPDX license check ([#44](https://github.com/ekaynac/kutuphane/pull/44)).
- kstd origin `assisted` with `reviewed_by`, `synthetic`, three-state `ai_use`, DPV legal basis; packages list `ai_generated` and `reviewed` ([#46](https://github.com/ekaynac/kutuphane/pull/46)).
- Profile `local-models`: local CPU embedder, reranker and chat proxy ([#49](https://github.com/ekaynac/kutuphane/pull/49)).
- More formats (`.txt`, `.json`, `.jsonl`, `.ndjson`, `.yaml`, `.toml`, `.sh`, `.ts`, `.js`, `.py`, `.html`, `.xml`, `.csv`, `.mdc`); quarantine; credential scan; allowlisted agent folders (`.claude/`, `.cursor/rules`, `.agents/`, `.codex/`). Publish your books again ([#51](https://github.com/ekaynac/kutuphane/pull/51)).
- Wider credential scan; `ingest --accept-finding`; JSONL split only at `\n`; full input lineage; local model server limits ([#53](https://github.com/ekaynac/kutuphane/pull/53)).
- Design and research: landscape, contribution guide, real-use plan, labelling v4, D59–D61 ([#45](https://github.com/ekaynac/kutuphane/pull/45), [#47](https://github.com/ekaynac/kutuphane/pull/47), [#48](https://github.com/ekaynac/kutuphane/pull/48), [#50](https://github.com/ekaynac/kutuphane/pull/50), [#52](https://github.com/ekaynac/kutuphane/pull/52)).

## 2026-10-21

- `kstd/reference/` conformance cases and evaluator ([#40](https://github.com/ekaynac/kutuphane/pull/40)).

## 2026-10-20

- Design and research: D55, vision draft, research map, kstd draft ([#36](https://github.com/ekaynac/kutuphane/pull/36), [#37](https://github.com/ekaynac/kutuphane/pull/37), [#38](https://github.com/ekaynac/kutuphane/pull/38), [#39](https://github.com/ekaynac/kutuphane/pull/39)).

## 2026-10-15

- Rerank of the top 30 hits through LLMDAP; one retrieval path; local-only books never go to a cloud rerank route ([#29](https://github.com/ekaynac/kutuphane/pull/29)).
- Compose runs LLMDAP with internal networks `db`, `web`, `gateway`, `models`; `deploy/llmdap/README.md` ([#30](https://github.com/ekaynac/kutuphane/pull/30)).
- No score threshold for answers ([#32](https://github.com/ekaynac/kutuphane/pull/32)).
- Profile `decision-models` (Laya); outbound network only for LLMDAP ([#34](https://github.com/ekaynac/kutuphane/pull/34)).
- Design and research: ontology v2 (D53), labelling v2 ([#27](https://github.com/ekaynac/kutuphane/pull/27), [#31](https://github.com/ekaynac/kutuphane/pull/31), [#33](https://github.com/ekaynac/kutuphane/pull/33), [#35](https://github.com/ekaynac/kutuphane/pull/35)).

## 2026-10-14

- `deploy/llmdap_contract.py` follows no redirects and tests `LLMDAP_GATEWAY_TRUST_SECRET` ([#28](https://github.com/ekaynac/kutuphane/pull/28)).
- Design and research: STE labelling guide ([#26](https://github.com/ekaynac/kutuphane/pull/26)).

## 2026-10-13

- Hybrid full-text and vector search; `kutuphane index`; full text when the query embedding fails; Core subject key for LLMDAP ([#24](https://github.com/ekaynac/kutuphane/pull/24)).
- `deploy/llmdap_contract.py`: run at install and after each LLMDAP upgrade ([#25](https://github.com/ekaynac/kutuphane/pull/25)).
- Design and research: M0 model measurement ([#23](https://github.com/ekaynac/kutuphane/pull/23)).

## 2026-10-12

- `kutuphane migrate`, `ingest`, `show` ([#5](https://github.com/ekaynac/kutuphane/pull/5)).
- `kutuphane grant`, `revoke`, `delegate`, `undelegate`, `read`; `activate` for agent instruction files ([#6](https://github.com/ekaynac/kutuphane/pull/6)).
- Case-insensitive file type checks ([#7](https://github.com/ekaynac/kutuphane/pull/7)).
- One-statement access decision; `cat` removed ([#8](https://github.com/ekaynac/kutuphane/pull/8)).
- JWT verification against JWKS; `kutuphane whoami`; `kutuphane explain` ([#9](https://github.com/ekaynac/kutuphane/pull/9)).
- `kutuphane search` with versioned citation handles ([#10](https://github.com/ekaynac/kutuphane/pull/10)).
- Multi-book rights in one statement; cloud routes need `cloud_ok` ([#11](https://github.com/ekaynac/kutuphane/pull/11)).
- `kutuphane ask` with `[n]` citations; `kutuphane reopen` ([#12](https://github.com/ekaynac/kutuphane/pull/12)).
- Reopen only by the same caller or user ([#13](https://github.com/ekaynac/kutuphane/pull/13)).
- Answer re-check of source books; `explain --answer` ([#14](https://github.com/ekaynac/kutuphane/pull/14)).
- HTTP API under `/v1/`, MCP at `/mcp`; Dockerfile and `deploy/egress_probe.py` ([#15](https://github.com/ekaynac/kutuphane/pull/15)).
- Reader UI at `/ui` with strict CSP; no start with pending migrations; `kutuphane dev-keys`, `dev-token` (`KUTUPHANE_DEV=1`) ([#16](https://github.com/ekaynac/kutuphane/pull/16)).
- `/v1/feedback` and `record_runbook_feedback` (removed later) ([#17](https://github.com/ekaynac/kutuphane/pull/17)).
- A refused write does not stay ([#18](https://github.com/ekaynac/kutuphane/pull/18)).
- Signed packages: `kutuphane keygen`, `trust`, `untrust`, `export`, `receive`, `approve-import`, `reject-import`, `imports` ([#19](https://github.com/ekaynac/kutuphane/pull/19)).
- Full-text recall@10 0.245 to 0.563 ([#21](https://github.com/ekaynac/kutuphane/pull/21)).
- Safe MCP errors; UI sign-out clears data; package key lock ([#22](https://github.com/ekaynac/kutuphane/pull/22)).
- Design and research: D1–D48, product brief, roadmap, M1 ([#1](https://github.com/ekaynac/kutuphane/pull/1), [#2](https://github.com/ekaynac/kutuphane/pull/2), [#3](https://github.com/ekaynac/kutuphane/pull/3), [#4](https://github.com/ekaynac/kutuphane/pull/4), [#20](https://github.com/ekaynac/kutuphane/pull/20)).
