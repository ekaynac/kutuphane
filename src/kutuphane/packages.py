"""Signed packages between installations (D23, D29, AT-13, AT-14). Network and physical media carry the same file.

Package = uncompressed tar with exactly: MANIFEST.json (canonical JSON), MANIFEST.sig (base64 Ed25519 over those
bytes) and content/<path> for every file the manifest lists. Nothing is extracted to disk; members are read in
memory with size limits; links, devices and unexpected names are refused.

Receiving side: receive() quarantines, verifies (trusted and unrevoked key, signature, every digest, recomputed
content id, sequence newer than any accepted), scans and diffs, and stores the verdict — rejected packages are
kept. Nothing reaches the catalog until a person approves: approve() re-checks key and sequence under row locks
(the key row FOR SHARE, so a revocation either lands first and refuses, or waits for the approval to finish) and
publishes in ONE transaction, with the receiving installation's own policy (D23). Any failure leaves the catalog
unchanged and the failure on record.
"""
import asyncio
import base64
import io
import json
import re
import tarfile
import time
from datetime import datetime

from psycopg.types.json import Jsonb

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, request_response

from . import agentfiles, authz, catalog, db, erasure, gate, ids, kstd, profiles, signing, skillscan
from .gate import Actor
from .policy import check_policy
from .source import MAX_FILE_BYTES, MAX_SOURCE_BYTES, TEXT_TYPES, AcceptedFinding, SourceError, read_file

FORMAT = "kutuphane-package/1"
MANIFEST, SIGNATURE, CONTENT = "MANIFEST.json", "MANIFEST.sig", "content/"
MAX_PACKAGE_BYTES = MAX_SOURCE_BYTES + 1024 * 1024
# The most that the release ingress forwards to `POST /v1/packages` (`client_max_body_size` of that location in
# deploy/nginx.conf; a test keeps the drain limit at or above it). A larger body never reaches Core.
MAX_INGRESS_BODY = 300 * 1024 * 1024
# The total time that Core spends to drain one refused upload. nginx `client_body_timeout` limits only the pause between
# two reads, so a client that sends one byte a second would hold the connection for ever. 60 s for 300 MiB is 5 MiB/s
# (40 Mbit/s), far below loopback and LAN speed, where the proxy and its clients are; a slower sender (a long WAN
# upload that is refused anyway) gets the answer with `Connection: close` and may see a reset.
DRAIN_SECONDS = 60.0
# Instruction-like phrases worth a human look before approval (findings never approve or reject by themselves).
MANIFEST_FIELDS = {"issuer": str, "book": str, "title": str, "content_id": str, "sequence": int, "created_at": int,
                   "files": list}
FILE_FIELDS = {"path": str, "sha256": str, "size": int}
SUSPICIOUS = re.compile(r"(?i)(ignore (all |the )?(previous|above) instructions|önceki talimatları (yok say|unut)|"
                        r"system prompt|sistem istemi|you are now|bundan sonra sen)")


class PackageError(ValueError):
    pass


class ErasedFile(PackageError):
    """The package lists a file whose bytes an erasure removed (D89): the receipt is refused and its bytes are not kept."""


# --- export and pack --------------------------------------------------------------------------------------

def export(conn, book: str, key, legal_basis: str | None = None) -> bytes:
    """Sign the book's current version. The sequence for (this key, book) advances in the same transaction.
    The refusals and the origin lists are those of _release(). A journal has no content version to export."""
    state = catalog.book_state(conn, book)
    if state is None:
        raise PackageError(f"no such book: {book}")
    if state["content_id"] is None:  # a journal (docs/24 §14): its notes are not exported in R1
        raise PackageError(f"{book} has no content version to export")
    rights = kstd.Rights(conn)
    infos = {e["path"]: info for e in state["files"]
             if (info := rights.info(book, state["content_id"], e["path"])) is not None}
    fields = _release(book, state["policy"], infos, legal_basis, [e["path"] for e in state["files"]])
    gone = erasure.of_digests(conn, [e["sha256"] for e in state["files"]])
    if gone:  # D89: the current version has files that an erasure removed; no package can be made of it
        raise PackageError(f"{sum(e['sha256'] in gone for e in state['files'])} file(s) erased "
                           f"({', '.join(sorted(set(gone.values())))}): publish a version without them before export")
    files = [(e["path"], catalog.read_file(conn, book, state["content_id"], e["path"])) for e in state["files"]]
    issuer = signing.fingerprint(key.public_key())
    with conn.transaction():
        seq = conn.execute(
            "INSERT INTO export_sequence (issuer, book, last_sequence) VALUES (%s, %s, 1) "
            "ON CONFLICT (issuer, book) DO UPDATE SET last_sequence = export_sequence.last_sequence + 1 "
            "RETURNING last_sequence", (issuer, book)).fetchone()[0]
    return _sign(key, {"book": book, "title": state["title"], "content_id": state["content_id"], "sequence": seq,
                       **fields}, files)


def pack(files: list, *, book: str, title: str, key, sequence: int, policy: dict,
         legal_basis: str | None = None) -> bytes:
    """#161: sign a folder (source.read_source) without a database. The folder follows its kstd.yaml as at ingest
    (an invalid manifest refuses) and gets the refusals of export. `policy` becomes the policy suggestion; the sender
    keeps no counter, so the caller names `sequence` and the receiver refuses one that is not newer (replay)."""
    if not re.fullmatch(ids.SLUG, book):
        raise PackageError(f"{book!r} is not a book slug")
    if not 1 <= sequence < 2**63:  # receive's range: a bigint column
        raise PackageError("sequence must be 1 or more")
    manifest = kstd.validate(files)
    infos = {f.path: info for f in files if manifest and (info := kstd.effective(manifest, f.path)) is not None}
    fields = _release(book, check_policy(policy), infos, legal_basis, [f.path for f in files])
    return _sign(key, {"book": book, "title": title, "sequence": sequence, **fields,
                       "content_id": ids.content_id({f.path: f.sha256 for f in files})},
                 [(f.path, f.data) for f in files])


def _release(book: str, policy: dict, infos: dict, legal_basis: str | None, paths) -> dict:
    """What may leave this node, and the manifest fields that say so: the policy suggestion, the legal basis and the
    origin lists. kstd: a file whose personal_data is not `no` or `synthetic` leaves the node only with a recorded
    legal basis (DPV codes, docs/11 §5). Files with origin `model`/`unknown` are listed as `ai_generated`;
    `assisted` files are listed in `reviewed` with their reviewer (EU AI Act Art. 50(4)); `tool` files are listed in
    `tool_made` with their software agent and carry no AI mark (docs/17). A file with `license: unknown` is never
    exported (#143, docs/11 §5.2): the package is refused. A file with no kstd item information (the content has no
    `kstd.yaml`) states no license, which is `unknown` (#218). `paths`: every file of the content."""
    if policy["sensitivity"] == "restricted":  # docs/09 §1: Sensitivity owns export
        raise PackageError(f"{book} is restricted: restricted content never leaves this installation in a package")
    unlicensed = sorted(p for p in paths if p != kstd.MANIFEST and (p not in infos or infos[p]["license"] == "unknown"))
    if unlicensed:  # docs/11 §5.2, #143: derivation stays in this installation; forwarding needs a license
        raise PackageError(f"{len(unlicensed)} file(s) have license unknown ({', '.join(unlicensed[:3])}"
                           f"{', …' if len(unlicensed) > 3 else ''}); export and forwarding need a license: "
                           f"add a {kstd.MANIFEST} with rights.license (docs/guide/kstd.md), or set rights.license in it")
    personal = [p for p, i in infos.items() if i["personal_data"] not in kstd.NO_LEGAL_BASIS_NEEDED]
    basis = None
    if personal:
        if not (isinstance(legal_basis, str) and legal_basis.strip()):
            raise PackageError(f"{len(personal)} file(s) may contain personal data ({', '.join(personal[:3])}"
                               f"{', …' if len(personal) > 3 else ''}); export needs a legal basis")
        try:
            basis = kstd.legal_basis(legal_basis)
        except kstd.KstdError as exc:
            raise PackageError(str(exc)) from None
    return {"policy_suggestion": policy, **({"legal_basis": basis} if basis else {}), **origin_marks(infos)}


def _sign(key, fields: dict, files: list[tuple[str, bytes]]) -> bytes:
    """The package of export and pack: the canonical manifest, its Ed25519 signature and the files."""
    manifest = {"format": FORMAT, "issuer": signing.fingerprint(key.public_key()), "created_at": int(time.time()),
                **fields,
                "files": [{"path": p, "sha256": ids.sha256_hex(d), "size": len(d)} for p, d in sorted(files)]}
    body = ids.canonical(manifest)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as tar:
        members = [(MANIFEST, body), (SIGNATURE, base64.b64encode(key.sign(body)))]
        members += [(CONTENT + p, d) for p, d in sorted(files)]
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(data), 0, 0o644
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()



ORIGIN_MARKS = ("ai_generated", "reviewed", "tool_made", "human_confirmed")


def origin_marks(infos: dict) -> dict:
    """The origin lists of a package manifest, from the item information of each file ({} without kstd.yaml).
    Export writes them; receive recomputes them from the enclosed kstd.yaml and refuses any difference.
    `human_confirmed` (docs/25 §7.6) lists the `human` files that carry `entered_by` or `confirmed_by`; it is
    written only when there is one, so a package without such a file has the lists of before."""
    if not infos:
        return {}
    confirmed = {p: {k: i.get(k) for k in kstd.HUMAN_DETAILS} for p, i in sorted(infos.items())
                 if i["origin"] == "human" and any(i.get(k) for k in kstd.HUMAN_DETAILS)}
    return {
        "ai_generated": sorted(p for p, i in infos.items() if i["origin"] in kstd.AI_GENERATED),
        "reviewed": {p: i["reviewed_by"] for p, i in sorted(infos.items()) if i["origin"] == "assisted"},
        "tool_made": {p: i["software_agent"] for p, i in sorted(infos.items()) if i["origin"] == "tool"},
        **({"human_confirmed": confirmed} if confirmed else {}),
    }

# --- receive ----------------------------------------------------------------------------------------------

def _members(data: bytes) -> dict[str, bytes]:
    if len(data) > MAX_PACKAGE_BYTES:
        raise PackageError("package too large")
    out, total = {}, 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
            for m in tar:
                if not m.isreg():
                    raise PackageError(f"{m.name!r}: only regular files are allowed")
                if m.name in out:
                    raise PackageError(f"{m.name!r}: duplicate member")
                if m.name not in (MANIFEST, SIGNATURE) and not m.name.startswith(CONTENT):
                    raise PackageError(f"{m.name!r}: unexpected member")
                if m.size > MAX_FILE_BYTES or total + m.size > MAX_SOURCE_BYTES:
                    raise PackageError(f"{m.name!r}: too large")
                total += m.size
                out[m.name] = tar.extractfile(m).read()
    except tarfile.TarError as exc:
        raise PackageError(f"not a valid package: {exc}") from None
    return out


def _has_nul(value) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(k) or _has_nul(v) for k, v in value.items())
    return isinstance(value, list) and any(_has_nul(v) for v in value)


RECORD_MAX = 200
RFC3339_UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,9})?Z")


def _check_accepted_by(value) -> None:
    """D85 S2: the optional consumer attestation {principal, at, record}, inside the signed manifest. The shape only;
    whether this installation honours it is the use policy's rule (usepolicy.admission)."""
    if not isinstance(value, dict) or set(value) != {"principal", "at", "record"}:
        raise PackageError("manifest accepted_by must be exactly {principal, at, record}")
    principal, at, record = value["principal"], value["at"], value["record"]
    if not (isinstance(principal, str) and principal.startswith("user:") and authz.PRINCIPAL.match(principal)):
        raise PackageError("manifest accepted_by.principal must be a user: principal such as user:<name>")
    if not (isinstance(at, str) and RFC3339_UTC.fullmatch(at)):
        raise PackageError("manifest accepted_by.at must be a UTC time such as 2026-11-11T09:30:00Z")
    try:
        datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        raise PackageError("manifest accepted_by.at is not a valid time") from None
    if not (isinstance(record, str) and 1 <= len(record) <= RECORD_MAX and record.isprintable()):
        raise PackageError(f"manifest accepted_by.record must be 1..{RECORD_MAX} printable characters")


def _manifest(body: bytes) -> dict:
    """Parse and type-check before anything else reads a field: a malformed manifest is a recorded rejection."""
    try:
        manifest = json.loads(body)
        canonical = ids.canonical(manifest)
    except (ValueError, RecursionError):  # includes lone surrogates that cannot be re-encoded
        raise PackageError("manifest is not valid JSON") from None
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise PackageError("unknown package format")
    if canonical != body:
        raise PackageError("manifest is not in canonical form")
    if _has_nul(manifest):  # PostgreSQL text and jsonb cannot hold it
        raise PackageError("manifest contains a NUL character")
    for name, kind in MANIFEST_FIELDS.items():
        if type(manifest.get(name)) is not kind:
            raise PackageError(f"manifest field {name!r} is missing or not a {kind.__name__}")
    for f in manifest["files"]:
        if not isinstance(f, dict) or any(type(f.get(n)) is not k for n, k in FILE_FIELDS.items()):
            raise PackageError("every manifest file entry needs path, sha256 and size")
    if "accepted_by" in manifest:
        _check_accepted_by(manifest["accepted_by"])
    return manifest


def _holds_erased(conn, data: bytes) -> bool:
    """D89: the package has a content member whose bytes an erasure removed (whatever else made it fail): its bytes
    are not kept. A package that cannot be read as a tar cannot be checked: once any digest is erased, it is not kept
    either (fail closed)."""
    try:
        members = _members(data)
    except PackageError:
        return conn.execute("SELECT EXISTS (SELECT 1 FROM erasure_item WHERE kind = 'digest')").fetchone()[0]
    return bool(erasure.of_digests(conn, [ids.sha256_hex(d) for n, d in members.items() if n.startswith(CONTENT)]))


def _verify(conn, members: dict[str, bytes], accept: frozenset = frozenset()) -> tuple[dict, list]:
    """Returns (manifest, source files). Raises PackageError with the first reason it is not acceptable. `accept`:
    the AcceptedFinding values of an approval (receipt accepts nothing)."""
    if MANIFEST not in members or SIGNATURE not in members:
        raise PackageError("manifest or signature missing")
    body = members[MANIFEST]
    manifest = _manifest(body)
    key = conn.execute("SELECT public_key, revoked_at FROM trusted_key WHERE fingerprint = %s FOR SHARE",
                       (manifest["issuer"],)).fetchone()
    if key is None:
        raise PackageError("signed by an unknown key")
    if key[1] is not None:
        raise PackageError("signed by a revoked key")
    try:
        signature = base64.b64decode(members[SIGNATURE], validate=True)
    except ValueError:
        raise PackageError("signature is not base64") from None
    if not signing.verify(bytes(key[0]), signature, body):
        raise PackageError("signature does not verify")
    listed = manifest["files"]
    if not listed:
        raise PackageError("manifest lists no files")
    names = {CONTENT + f["path"] for f in listed}
    if names != {n for n in members if n.startswith(CONTENT)} or len(names) != len(listed):
        raise PackageError("package content does not match the manifest file list")
    files = []
    gone = erasure.of_digests(conn, [f["sha256"] for f in listed])
    for f in listed:
        if f["sha256"] in gone:  # D89: erased bytes are never taken in again
            raise ErasedFile(f"file {f['path']}: erased ({gone[f['sha256']]}): its bytes are not accepted")
        data = members[CONTENT + f["path"]]
        if ids.sha256_hex(data) != f["sha256"] or len(data) != f["size"]:
            raise PackageError(f"{f['path']}: digest or size mismatch")
        try:
            files.append(read_file(f["path"], data, accept))
        except (SourceError, ValueError) as exc:
            raise PackageError(str(exc)) from None
    if ids.content_id({sf.path: sf.sha256 for sf in files}) != manifest["content_id"]:
        raise PackageError("content id does not match the files")
    try:  # the origin lists are claims of the sender: they must follow from the enclosed, valid kstd.yaml
        enclosed = kstd.validate(files)
    except kstd.KstdError as exc:
        raise PackageError(f"enclosed {kstd.MANIFEST} is not valid: {exc}") from None
    infos = {f.path: info for f in files if enclosed and (info := kstd.effective(enclosed, f.path)) is not None}
    expected = origin_marks(infos)
    if {k: manifest[k] for k in ORIGIN_MARKS if k in manifest} != expected:
        raise PackageError(f"origin lists ({', '.join(ORIGIN_MARKS)}) do not match the enclosed {kstd.MANIFEST}")
    if not 1 <= manifest["sequence"] < 2**63:  # a bigint column
        raise PackageError("invalid sequence")
    last = _last_sequence(conn, manifest["issuer"], manifest["book"])
    if manifest["sequence"] <= last:
        raise PackageError(f"replay: sequence {manifest['sequence']} is not newer than accepted {last}")
    return manifest, files


def _last_sequence(conn, issuer, book, lock=False) -> int:
    row = conn.execute("SELECT last_sequence FROM package_sequence WHERE issuer = %s AND book = %s"
                       + (" FOR UPDATE" if lock else ""), (issuer, book)).fetchone()
    return row[0] if row else 0


def _scan(files) -> list[dict]:
    """Findings for the person who approves, never an approval or a rejection by themselves. The SkillSpector scan
    of each skill folder (D71) is a proposal here; the publication at approval records the scans that block
    `activate`. Each open personal-data finding (G35) is listed with the file digest: a `cloud_ok` approval needs
    its acceptance (`--accept-finding`), as ingest does (Astra review #19)."""
    findings, skills = [], agentfiles.skill_dirs(f.path for f in files)
    for f in files:
        if agentfiles.is_instruction({"path": f.path, "okf_type": f.okf_type}, skills):
            findings.append({"path": f.path, "kind": "agent_instruction",
                             "note": "Ajan talimatı (K3): etkinleştirme ayrı izin ister"})
        if f.quarantine:
            findings.append({"path": f.path, "kind": "quarantined", "note": f.quarantine})
        if f.media_type.startswith("text/") or f.media_type in TEXT_TYPES.values():
            for m in SUSPICIOUS.finditer(f.data.decode("utf-8", errors="replace")):
                findings.append({"path": f.path, "kind": "instruction_like_text", "match": m.group(0)})
    findings += [{"path": d["path"], "kind": "personal_data", **d} for d in catalog.data_findings(files)]
    return findings + [skillscan.finding(path, scan) for path, scan in skillscan.scan_files(files)]


def _diff(conn, book: str, files) -> dict:
    state = catalog.book_state(conn, book)
    before = {f["path"]: f["sha256"] for f in (state["files"] if state and state["files"] else [])}
    after = {f.path: f.sha256 for f in files}
    return {"added": sorted(after.keys() - before.keys()), "removed": sorted(before.keys() - after.keys()),
            "changed": sorted(p for p in after.keys() & before.keys() if after[p] != before[p])}


def _submitter(actor: Actor | None) -> tuple:
    if actor is None:  # the CLI: the operator at the console
        return None, None, None, None
    return actor.principal, actor.on_behalf_of, actor.channel, actor.client_id


def receive(conn, data: bytes, submitter: Actor | None = None) -> dict:
    """The receipt of `_receive`, with the erasure lock held from the check of the erased digests to the write (D89):
    an erasure that commits meanwhile waits for this transaction, and its own check then sees the stored package."""
    with conn.transaction():
        erasure.lock(conn)
        return _receive(conn, data, submitter)


def _receive(conn, data: bytes, submitter: Actor | None = None) -> dict:
    """Quarantine + verify + scan + diff. Never touches the catalog. Every outcome is recorded. `submitter`: the
    verified caller of `submit` (HTTP or MCP, #139); None for the CLI."""
    who = _submitter(submitter)
    try:
        manifest, files = _verify(conn, _members(data))
    except PackageError as exc:
        # an oversized input is not stored, only refused; nor is a package that holds erased bytes (D89)
        kept = data if len(data) <= MAX_PACKAGE_BYTES and not _holds_erased(conn, data) else b""
        pid = conn.execute("INSERT INTO package_import (status, package, reasons, submitted_by, submitted_for, "
                           "submitted_channel, submitted_client_id) VALUES ('rejected', %s, %s, %s, %s, %s, %s) "
                           "RETURNING id", (kept, Jsonb([str(exc)]), *who)).fetchone()[0]
        return {"id": pid, "status": "rejected", "reasons": [str(exc)]}
    findings, diff = _scan(files), _diff(conn, manifest["book"], files)
    pid = conn.execute(
        "INSERT INTO package_import (status, issuer, book, sequence, content_id, manifest, package, findings, diff, "
        "submitted_by, submitted_for, submitted_channel, submitted_client_id) "
        "VALUES ('verified', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (manifest["issuer"], manifest["book"], manifest["sequence"], manifest["content_id"], Jsonb(manifest), data,
         Jsonb(findings), Jsonb(diff), *who)).fetchone()[0]
    return {"id": pid, "status": "verified", "book": manifest["book"], "sequence": manifest["sequence"],
            "findings": findings, "diff": diff, "policy_suggestion": manifest.get("policy_suggestion"),
            "legal_basis": manifest.get("legal_basis"), "ai_generated": manifest.get("ai_generated"),
            "reviewed": manifest.get("reviewed"), "tool_made": manifest.get("tool_made")}


# --- decide -----------------------------------------------------------------------------------------------

def manifest_sha256(package: bytes) -> str:
    """The digest that a passkey act signs for a package: SHA-256 of the exact stored MANIFEST.json bytes."""
    return ids.sha256_hex(_members(package)[MANIFEST])


def check_signed(manifest_body: bytes, item: dict) -> None:
    """D85 S3: the import is still the one that the person saw (manifest digest, book, content id)."""
    manifest = json.loads(manifest_body)
    if (ids.sha256_hex(manifest_body), manifest.get("book"), manifest.get("content_id")) != (
            item["manifest_sha256"], item["book"], item["content_id"]):
        raise PackageError("the stored manifest, book or content id is not the one that was signed")


def approve(conn, import_id: int, *, by: str, policy: dict | None = None, profile: str = "chunked",
            accept=(), admit=None, signed: tuple[int, dict] | None = None) -> catalog.Published:
    """A person approves; this installation's own policy applies. Atomic: all of it or none of it. `accept`: the
    AcceptedFinding values of the personal-data findings that this person reviewed (a `cloud_ok` book refuses an
    open one at publication, catalog.py); each must match a finding of the package.
    `admit` (D85 S2, `usepolicy.admit`): no person; after the same re-verification, `admit(conn, manifest, files,
    findings)` returns the use policy that admits the package (book policy, attester, id) or raises
    usepolicy.NotAdmitted, which leaves the import `verified`. `by` then only names the decider of a failure.
    `signed` (D85 S3, `(act seq, item)` of a `package` act): `by` is the signer and `policy` the signed one; the
    stored manifest and content id must be the signed ones, the act is recorded in the publication, and a failure
    is only raised: the import stays `verified` and nothing is written."""
    policy = None if admit else check_policy(policy)
    accept = frozenset(accept)
    try:
        with conn.transaction():
            row = conn.execute("SELECT status, package, findings FROM package_import WHERE id = %s FOR UPDATE",
                               (import_id,)).fetchone()
            if row is None:
                raise PackageError(f"no such import: {import_id}")
            if row[0] != "verified":
                raise PackageError(f"import {import_id} is {row[0]}, not verified")
            members = _members(bytes(row[1]))
            manifest = json.loads(members[MANIFEST])
            if signed:
                check_signed(members[MANIFEST], signed[1])
            # Serialize concurrent approvals for this (key, book): make sure the row exists, then lock it.
            conn.execute("INSERT INTO package_sequence (issuer, book, last_sequence) VALUES (%s, %s, 0) "
                         "ON CONFLICT (issuer, book) DO NOTHING", (manifest["issuer"], manifest["book"]))
            _last_sequence(conn, manifest["issuer"], manifest["book"], lock=True)
            manifest, files = _verify(conn, members, accept)  # the key may be revoked or a newer package accepted
            used = {AcceptedFinding(f.path, f.sha256, rule) for f in files for rule in f.accepted}
            if unused := sorted(accept - used):
                raise ValueError(f"--accept-finding {unused[0]} matches no finding of the package")
            grant = admit(conn, manifest, files, row[2]) if admit else None
            published = catalog.publish(conn, book=manifest["book"], title=manifest["title"], files=files,
                                        policy=grant.policy if grant else policy, profile=profiles.spec(profile),
                                        approved_by=grant.principal if grant else by, package_import=import_id,
                                        use_policy=grant.id if grant else None, act=signed[0] if signed else None)
            conn.execute("UPDATE package_sequence SET last_sequence = GREATEST(last_sequence, %s) "
                         "WHERE issuer = %s AND book = %s", (manifest["sequence"], manifest["issuer"], manifest["book"]))
            conn.execute("UPDATE package_import SET status = 'published', decided_by = %s, decided_at = now() "
                         "WHERE id = %s", (f"policy:{grant.id}" if grant else by, import_id))
            return published
    except PackageError as exc:  # the package itself is not acceptable (any more): final
        if not signed:
            conn.execute("UPDATE package_import SET status = 'rejected', reasons = reasons || %s, decided_by = %s, "
                         "decided_at = now() WHERE id = %s AND status = 'verified'",
                         (Jsonb([f"at approval: {exc}"]), by, import_id))
        raise
    except ValueError as exc:  # the chosen publication failed (e.g. profile limits): on record, can be retried
        if not signed:
            conn.execute("UPDATE package_import SET reasons = reasons || %s WHERE id = %s AND status = 'verified'",
                         (Jsonb([f"approval by {by} failed: {exc}"]), import_id))
        raise


def reject(conn, import_id: int, *, by: str, reason: str) -> bool:
    book = conn.execute("SELECT book FROM package_import WHERE id = %s", (import_id,)).fetchone()
    if book is not None and book[0] is not None:  # a refused package (never verified) names no book
        catalog.require_curate(conn, by, book[0])
    row = conn.execute("UPDATE package_import SET status = 'rejected', reasons = reasons || %s, decided_by = %s, "
                       "decided_at = now() WHERE id = %s AND status = 'verified' RETURNING id",
                       (Jsonb([f"rejected by {by}: {reason}"]), by, import_id)).fetchone()
    return row is not None


# --- trust ------------------------------------------------------------------------------------------------

def trust(conn, public_pem: bytes, *, expected_fingerprint: str, name: str, by: str) -> str:
    """Trust root: the administrator must state the fingerprint they confirmed out of band; a mismatch refuses."""
    public = signing.load_public(public_pem)
    actual = signing.fingerprint(public)
    if actual != expected_fingerprint:
        raise PackageError(f"fingerprint mismatch: key is {actual}")
    conn.execute("INSERT INTO trusted_key (fingerprint, public_key, name, added_by) VALUES (%s, %s, %s, %s)",
                 (actual, signing.raw_public(public), name, by))
    return actual


def revoke_key(conn, fingerprint: str) -> bool:
    row = conn.execute("UPDATE trusted_key SET revoked_at = now() WHERE fingerprint = %s AND revoked_at IS NULL "
                       "RETURNING fingerprint", (fingerprint,)).fetchone()
    return row is not None


# --- submit over HTTP and MCP (#139) -------------------------------------------------------------------------
# A consumer application (e.g. InfraMedic) sends a package that it signed; the receipt is the CLI `receive`, and a
# person still approves with `approve-import` (no route or tool approves). The caller needs `propose` on the book
# that the manifest names: the right to propose content for a person to accept (D53: it also gates the status).
# The issuer of the files is the verified signature and the origins come from the signed kstd.yaml (D74); the
# caller is only recorded (D70: a client-credentials principal is an agent, and it does not become the issuer).

SUBMIT_MODE = "propose"
SUBMIT_ACTION = "submit_package"
# The status that a submitter reads: a verified package with findings waits for a person who reads them.
STATUS = {"published": "approved", "rejected": "refused"}


class PackageTooLarge(ValueError):
    pass


def _target(data: bytes) -> str:
    """The book that the manifest names, read before anything is stored (a caller without the right stores
    nothing). The full verification runs in receive()."""
    if len(data) > MAX_PACKAGE_BYTES:
        raise PackageTooLarge("package too large")
    try:
        members = _members(data)
        if MANIFEST not in members:
            raise PackageError("manifest missing")
        book = _manifest(members[MANIFEST])["book"]
    except PackageError as exc:
        raise ValueError(f"not a readable package: {exc}") from None
    if not authz.OBJECT.match(f"book:{book}"):
        raise ValueError("the manifest book is not a book slug")
    return book


def submit(conn, actor: Actor, data: bytes) -> dict:
    """Authorize `propose` on the manifest's book, then receive() with the caller recorded. Returns the status."""
    book = _target(data)
    obj = f"book:{book}"
    if conn.execute("SELECT 1 FROM journal WHERE book = %s", (book,)).fetchone():
        raise ValueError(f"{book} is a journal: a package publishes a content book, never a journal")
    verdict = authz.decide(conn, actor.principal, actor.on_behalf_of, obj, [SUBMIT_MODE])
    decision = verdict.decisions[SUBMIT_MODE]
    gate.log_event(conn, actor, SUBMIT_ACTION, obj, SUBMIT_MODE, decision, verdict.policy_id, None, None)
    if not decision.allowed:
        raise gate.Denied(f"{SUBMIT_ACTION}: no current right on {obj}")
    return status(conn, actor, receive(conn, data, actor)["id"])


def status(conn, actor: Actor, import_id) -> dict:
    """The import status for the caller that submitted it (anyone else: not found): received, findings (verified,
    with findings for the person who approves), approved (published) or refused (with the reasons). The `diff`
    compares with the receiving catalog, so it is given only with a current `read` on the book; else it is null
    (Astra review #20: `propose` alone must not list the catalog's files)."""
    if type(import_id) is not int or not 1 <= import_id < 2**63:
        raise gate.NotFound("no such import")
    row = conn.execute(
        "SELECT id, status, issuer, book, sequence, content_id, findings, diff, reasons, received_at, decided_at, "
        "decided_by FROM package_import WHERE id = %s AND submitted_by = %s AND submitted_for IS NOT DISTINCT FROM %s",
        (import_id, actor.principal, actor.on_behalf_of)).fetchone()
    if row is None:
        raise gate.NotFound("no such import")
    pid, state, issuer, book, sequence, content_id, findings, diff, reasons, received, decided, decided_by = row
    if diff is not None and not authz.decide(conn, actor.principal, actor.on_behalf_of, f"book:{book}",
                                             ["read"]).decisions["read"].allowed:
        diff = None
    shown = STATUS.get(state) or ("findings" if findings else "received")
    return {"id": pid, "status": shown, "issuer": issuer, "book": book, "sequence": sequence,
            "content_id": content_id, "findings": findings, "diff": diff, "reasons": reasons,
            "received_at": received.isoformat(), "decided_at": decided.isoformat() if decided else None,
            "decided_by": decided_by}


def op_submit(dsn, actor: Actor, data: bytes) -> dict:
    with db.connect(dsn) as conn:
        return submit(conn, actor, data)


def op_status(dsn, actor: Actor, import_id) -> dict:
    with db.connect(dsn) as conn:
        return status(conn, actor, import_id)


def _from_base64(text) -> bytes:
    if not isinstance(text, str):
        raise ValueError("package_base64 must be a string")
    if len(text) > (MAX_PACKAGE_BYTES + 2) // 3 * 4:
        raise PackageTooLarge("package too large")
    try:
        return base64.b64decode(text, validate=True)
    except ValueError:
        raise ValueError("package_base64 is not base64") from None


def register_mcp(mcp, deps) -> None:
    @mcp.tool()
    @deps.mcp_errors
    async def submit_package(package_base64: str) -> dict:
        """Submit a signed Kütüphane package (base64 of the tar that `kutuphane export` writes; needs propose on the
        book that its manifest names). The same checks as `kutuphane receive` run: a trusted, unrevoked key, the
        signature, every digest, a newer sequence. Nothing is published: a person approves it with
        `kutuphane approve-import`. Returns the import status: received, findings, approved or refused."""
        return await run_in_threadpool(op_submit, deps.dsn, deps.mcp_actor(), _from_base64(package_base64))

    @mcp.tool()
    @deps.mcp_errors
    async def package_status(import_id: int) -> dict:
        """The status of a package that you submitted (no grant; your own submissions only): received, findings (a person reads them before approval),
        approved (published) or refused (with the reasons)."""
        return await run_in_threadpool(op_status, deps.dsn, deps.mcp_actor(), import_id)


async def _package_body(request: Request) -> bytes:
    """The raw body, read up to the size limit: a larger body is refused before it is all read."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_PACKAGE_BYTES:
        raise PackageTooLarge("package too large")
    data = bytearray()
    async for part in request.stream():
        data += part
        if len(data) > MAX_PACKAGE_BYTES:
            raise PackageTooLarge("package too large")
    return bytes(data)


class DrainUnreadBody:
    """ASGI wrapper (#268): before the first byte of the response, read and discard the rest of the request body, up to
    `limit` bytes and `DRAIN_SECONDS` seconds. The drain is response-agnostic: it runs for every answer that is sent
    with the body unread, so 401, 413 and any other early status take the same path (the package route has no 403 of
    its own: `gate.Denied` comes from `submit`, after the whole body is read). Core refuses early and must not close
    the connection while the client or the proxy still sends: closing a socket with unread data makes the kernel send
    a reset, which destroys the answer on its way (nginx then shows 502 instead of Core's error). Nothing is stored or
    kept: each chunk is dropped. When the byte bound or the time budget runs out, the answer goes out with
    `Connection: close` and the rest of the body stays unread (a reset may follow). A declared length above `limit` is
    not drained (the proxy refuses these itself; a direct client gets the answer and a closed connection), and a
    request that waits for `100 Continue` is not drained either (its body is not sent: the refusal is the answer to
    it). A class, so that `Route` takes it as an ASGI app."""

    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        declared = headers.get(b"content-length", b"")
        oversized = declared.isdigit() and int(declared) > self.limit
        unread = True  # the body is not all read yet
        asked = False  # the app has called receive(): uvicorn has sent `100 Continue` if the client waits for it

        async def tracked_receive():
            nonlocal unread, asked
            asked = True
            message = await receive()
            if message["type"] != "http.request" or not message.get("more_body", False):
                unread = False
            return message

        async def drained_send(message):
            nonlocal unread
            if message["type"] == "http.response.start" and unread:
                unread = False
                waits_for_continue = not asked and headers.get(b"expect", b"").lower() == b"100-continue"
                if oversized or waits_for_continue or not await _discard_body(receive, self.limit):
                    # The body stays unread (above the bound, not sent, too slow, too long, or the client left): the
                    # connection is not fit for a next request, so the answer closes it. A reset may follow for a
                    # client that still sends, and a proxy may then show 502: such a sender gets no more of Core's time.
                    message = {**message, "headers": [*message.get("headers", []), (b"connection", b"close")]}
            await send(message)

        await self.app(scope, tracked_receive, drained_send)


async def _discard_body(receive, limit: int) -> bool:
    """Read and drop the rest of the body. True: it is all read. False: the byte bound or the time budget
    `DRAIN_SECONDS` ran out first, or the client left."""
    async def read_all() -> bool:
        seen = 0
        while seen <= limit:
            message = await receive()
            if message["type"] != "http.request":
                return False  # the client left
            seen += len(message.get("body", b""))
            if not message.get("more_body", False):
                return True
        return False
    try:
        return await asyncio.wait_for(read_all(), DRAIN_SECONDS)
    except asyncio.TimeoutError:
        return False


def http_routes(deps, endpoint) -> list[Route]:
    async def h_submit(request, actor):
        try:
            data = await _package_body(request)
        except PackageTooLarge:
            return JSONResponse({"error": f"package too large (limit {MAX_PACKAGE_BYTES} bytes)"}, status_code=413)
        return JSONResponse(await run_in_threadpool(op_submit, deps.dsn, actor, data), status_code=201)

    async def h_status(request, actor):
        raw = request.path_params["import_id"]
        import_id = int(raw) if raw.isdigit() and len(raw) < 20 else 0
        return JSONResponse(await run_in_threadpool(op_status, deps.dsn, actor, import_id))

    return [Route("/v1/packages", DrainUnreadBody(request_response(endpoint(h_submit)), MAX_INGRESS_BODY),
                  methods=["POST"]),
            Route("/v1/packages/{import_id}", endpoint(h_status), methods=["GET"])]
