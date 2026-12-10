# Consumers of the Kütüphane surface

Read this when a change touches the **surface**. The change is done when the PR body has a `Consumer compatibility`
section with one line for each consumer below, and each "unchanged" line has a grep or a test run behind it.

## What counts as the surface

- **MCP:** tool names, arguments, result keys, error texts, and the protocol envelope (2026-07-28: stateless, with the
  `Mcp-Method` and `Mcp-Name` headers; the result is JSON text in `content[0].text`).
- **HTTP:** routes, parameters, bodies and status codes.
- **Authorization:** grant modes and what each one permits; the defaults of `journal create`.
- **Identity:** token claims, issuers, principal prefixes, and the `kutuphane dev-token` flags.
- **Packages:** the format (`kutuphane-package/1`, `docs/guide/operations.md` "Package format") and the behaviour of
  `receive` and `approve-import`.
- **Reader facts:** the `publication` object (`list_books`, `GET /v1/books`, `list_files`, search hits,
  `open_citation`) and the note item key `acceptance`.
- **CLI:** the commands and flags that a consumer runs: `dev-token`, `journal create`, `agent add`, `grant`, `pack`,
  `receive`.

## The consumers

### 1. nöbetçi-mcp memory client (`~/nobetci-mcp/nobetci_mcp/memory.py`)

- **Uses:**
  - `query_notes`, `propose_note`, `link_notes`, `record_outcome` over MCP 2026-07-28, with one `tools/call` per
    request (`:54-65`).
  - The result keys `items`, `standing`, `text`, `scope.paths`, `ref`, `status`, `recurrence`, and
    `candidates[].ref/standing/match/similarity` (`:289-361`).
- **Error texts:** it classifies errors by **text prefix** (`:96-103`). These strings are a contract: `Error executing
  tool`, `forbidden`, `not found`, `limit reached`, `at most 3 open jobs`, `reused with another request`,
  `authorization changed`, `internal error`, `model service`.
- **How it breaks:** silently. A failed call turns memory off for that job, and the job runs on (`:7-9`). Its own
  tests use a fake Kütüphane, so they stay green.
- **Check:** grep Kütüphane's `src/` for each changed string or key, and compare it with the lines above.
- **Announce:** an issue in `ekaynac/nobetci-mcp` that names the PR.
- **Since D89 S2 (legal erasure):** all additive. A redacted note comes as `standing: retired`, `text: null`,
  `withheld: "erased"` and a new key `erased: "er_…"`. `open_citation` and `propose_note` (for a caller who may read the
  journal) return `not found: erased (er_…)`; `link_notes`, `record_outcome` and a creation link to an erased note
  return the plain `not found` (`no such note: …`). The prefix `not found` is the same, so the classification by
  prefix does not change. The check for the next change: grep `memory.py` for `erased` and
  `withheld`.
- **Since D89 S4:** all additive. `left` of `since` also lists a note that a legal erasure removed
  (`standing: retired`, plus the new key `erased`); a passage citation of an erased passage has the new key `erased`
  next to its `status`. `journal export` and `decisions export` give an erased note `text: null`, `withheld: "erased"`
  and `erased`. No key is renamed, no value of `standing` or `status` is new. The check for the next change: the same
  grep of `memory.py` for `erased` and `withheld`; a client that caches note text must drop a note that is in `left`.

### 2. Coding-harness sessions (omp, Claude Code, Codex)

- **Uses:**
  - the `kutuphane` MCP, with the skill `.claude/skills/kutuphane-memory` from this repository;
  - one principal per project (`~/nobetci-mcp/ops/README.md` "Kütüphane identities");
  - tokens from `~/nobetci-mcp/ops/kutuphane-agent-tokens:20-21`
    (`KUTUPHANE_DEV=1 kutuphane dev-token <p> --agent --client-id <p> --private-key … --issuer …/dev`, every 4 h).
- **How it breaks:**
  - A renamed tool, argument or result field makes the skill wrong: agents waste turns, or write notes in the wrong
    shape.
  - A changed `dev-token` flag stops the minter: every session loses memory within 4 h.
- **Check:** grep `.claude/skills/kutuphane-memory/SKILL.md` for each changed name. Run the minter once:
  `systemctl --user start omp-kutuphane-tokens`.
- **Announce:** change the skill **in the same PR**, and change the README recipe in `ekaynac/nobetci-mcp`.
- **Since D89 S2 (legal erasure):** the skill has the row `erased` in the table of fields and the line for
  `not found: erased (er_…)`. **Since S4:** the skill says that `left` also lists a note that was legally erased
  (`erased: er_…`) and that the text must then be dropped.

### 3. InfraMedic (#144)

- **Uses:** it has no client code yet. Its build follows a written contract:
  - the issuer contract on #144: EdDSA, `aud: kutuphane`, prefixes `user:im.` and `agent:inframedic-`;
  - the W4 design `~/nobetci-dev/docs/research/2026-10-31-kutuphane-integration-design.md`:
    - `/v1/books`, `/v1/books/{book}/files`;
    - `/v1/search` with `platform`, `version` and `max_chars`;
    - `/v1/citation`, `/v1/files/…`, `/v1/notes` (GET and POST);
    - `/v1/packages`, and `X-Correlation-Id`;
  - the package format;
  - the `publication` facts of a book version: `channel`, `issuer_key`, `sequence` and, since D85 S1, `acceptance`
    (`{kind, by, at, legacy}`; before: `approved_by`). InfraMedic shows them for "which version, accepted by whom";
  - the person's step on the Kütüphane side: `approve-import` (since D85 S1 it needs `KUTUPHANE_CURATOR_DSN` and
    `curate` for `--by`);
  - since D85 S2, an optional signed manifest field `accepted_by` `{principal: "user:im.<key>", at, record:
    "inframedic:<installation id>:audit:<seq_key>"}`: with a use policy for its key, a clean attested package is
    published by `kutuphane imports publish-admitted` (a timer) as `acceptance.kind` `consumer_attested`; `package_status`
    `decided_by` is then `policy:<id>`. A package without it is unchanged.
  - since D85 S3, a curator can approve or reject a package on the phone (curator web, passkey act), single or bulk;
    `kutuphane imports publish-admitted` applies it. `package_status` `decided_by` is then the signer, a `user:` (as for
    `approve-import`); `acceptance.kind` is `curator_passkey`; the status words (`approved`, `refused`, `findings`) are
    unchanged. A signed package may stay `findings` for longer: until the timer applies the act (within a minute).
- **How it breaks:** its P1 and P2 code is built against the old contract.
- **Since D89 S2 (legal erasure):** `GET /v1/books/{book}/files` entries have `erased: true` (only for an erased file,
  with `passages: 0`); `GET /v1/files/…` and `GET /v1/citation` answer `404` with `not found: erased (er_…)` to a caller
  who may read the book; `package_status.reasons` has `file <path>: erased (er_…): its bytes are not accepted` and the
  status words (`approved`, `refused`, `findings`) are the same. InfraMedic must delete the file in its own source and
  must not send the same digest again: it would be `rejected`. Comment on #144 with the PR.
- **Check:** compare the change with the routes and fields above.
- **Announce:** a comment on #144 that gives the change, the PR and the migration step.

## The PR section

```
## Consumer compatibility
- nöbetçi-mcp memory.py: unchanged (grep: …) | breaks: … → nobetci-mcp#…
- harness sessions / kutuphane-memory: unchanged | skill updated in this PR | minter: …
- InfraMedic (#144): unchanged | breaks: … → comment on #144
```

A new consumer (a new client, a new skill, a new identity recipe) gets its own section in this file, in the PR that
adds it.
