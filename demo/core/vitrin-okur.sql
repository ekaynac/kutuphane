-- The read-only role of the showcase web service (`vitrin_okur`). It can SELECT the tables that the showcase screens
-- show (model calls, erasure records, package story, publications, Standing events) and nothing else: no note text,
-- no file bytes, no package bytes, no answers. It cannot write: it has no INSERT, UPDATE or DELETE right, and its
-- sessions are read-only with a 5 second limit per statement.
-- Run as the owner, after deploy/db-roles.sql, in the database `kutuphane`.
GRANT CONNECT ON DATABASE kutuphane TO vitrin_okur;
GRANT USAGE ON SCHEMA public TO vitrin_okur;
GRANT SELECT ON model_call, erasure, erasure_item, trusted_key, use_policy, publication, book, content_version,
    policy_version, standing_event TO vitrin_okur;
GRANT SELECT (id, received_at, status, issuer, book, sequence, content_id, manifest, reasons, findings, diff,
    decided_by, decided_at, submitted_by, submitted_for, submitted_channel, submitted_client_id)
    ON package_import TO vitrin_okur;   -- not `package`: the bytes of the archive
GRANT SELECT (id, principal, on_behalf_of, status) ON ask_job TO vitrin_okur;
    -- not the question: a restarted web service only learns which ask jobs still run (it keeps a model slot for each)
ALTER ROLE vitrin_okur SET default_transaction_read_only = on;
ALTER ROLE vitrin_okur SET statement_timeout = '5s';
ALTER ROLE vitrin_okur CONNECTION LIMIT 8;
