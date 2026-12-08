-- D89 (#271, S1): legal erasure. The record of an erasure is append-only and hash-chained; it holds ids and hashes,
-- never erased content, a name or free text. Additive: every column is new and null, so earlier code runs on.
-- `prev` is 32 zero bytes for the first record. hash = sha256(prev || canonical body); id = 'er_' + hex(hash);
-- signature = the installation key's Ed25519 signature over hash; signer = its fingerprint.
CREATE TABLE erasure (
    seq         bigint PRIMARY KEY DEFAULT nextval('memory_seq'),
    id          text NOT NULL UNIQUE,
    at          timestamptz NOT NULL,
    ordered_by  text NOT NULL CHECK (ordered_by LIKE 'user:%'),
    basis       text NOT NULL CHECK (basis IN ('kvkk_m7', 'gdpr_17', 'court_order', 'contract', 'other')),
    request_ref text NOT NULL CHECK (request_ref ~ '^[A-Za-z0-9._:/#-]{1,80}$'),  -- a ticket number, never a name
    summary     jsonb NOT NULL CHECK (jsonb_typeof(summary) = 'object'),         -- counts and kinds only
    prev        bytea NOT NULL CHECK (octet_length(prev) = 32),
    hash        bytea NOT NULL CHECK (octet_length(hash) = 32),
    signer      text NOT NULL,
    signature   bytea NOT NULL CHECK (octet_length(signature) = 64),
    CHECK (id = 'er_' || encode(hash, 'hex'))
);

-- What an erasure removed: the block list for re-entry and the list to apply again after a restore.
-- ref: the digest (digest), the note id nt_… (note), the answer id (answer), the import id (import).
-- sha256: the hash of the erased content where ref is not one itself (answer body, import package).
CREATE TABLE erasure_item (
    erasure bigint NOT NULL REFERENCES erasure(seq),
    kind    text NOT NULL CHECK (kind IN ('digest', 'note', 'answer', 'import')),
    ref     text NOT NULL,
    sha256  bytea CHECK (octet_length(sha256) = 32),
    PRIMARY KEY (kind, ref)
);
CREATE INDEX erasure_item_erasure ON erasure_item (erasure);

CREATE FUNCTION erasure_append_only() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    RAISE EXCEPTION '% is append-only (D89)', TG_TABLE_NAME;
END $$;
CREATE TRIGGER erasure_append_only BEFORE UPDATE OR DELETE ON erasure
    FOR EACH ROW EXECUTE FUNCTION erasure_append_only();
CREATE TRIGGER erasure_append_only_truncate BEFORE TRUNCATE ON erasure
    FOR EACH STATEMENT EXECUTE FUNCTION erasure_append_only();
CREATE TRIGGER erasure_item_append_only BEFORE UPDATE OR DELETE ON erasure_item
    FOR EACH ROW EXECUTE FUNCTION erasure_append_only();
CREATE TRIGGER erasure_item_append_only_truncate BEFORE TRUNCATE ON erasure_item
    FOR EACH STATEMENT EXECUTE FUNCTION erasure_append_only();

-- A received package is a tar of MANIFEST.json, MANIFEST.sig and content/<path> members (packages.py). Its erased form
-- holds no content: no member but the first two, MANIFEST.json equal to the row's `manifest`, MANIFEST.sig the base64 shape of a 64-byte
-- Ed25519 signature (88 characters; SQL cannot check the signature itself),
-- and every other byte of the header, the padding and the end of the archive zero or a plain octal digit. An empty
-- tar (or no bytes at all) is clean. Read block by block: a 512-byte header, the data padded to 512, zero blocks.
-- Any other shape (a long name, a PAX or GNU extension, a size in base 256, bytes after the end) is refused, so a
-- package of another form is never taken for clean.
CREATE FUNCTION erasure_package_has_no_content(pkg bytea, manifest jsonb) RETURNS boolean LANGUAGE plpgsql IMMUTABLE
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    n integer := octet_length(pkg);
    pos integer := 0;
    hdr bytea;
    member text;
    size bigint;
    padded bigint;
    body bytea;
    c integer;
    seen text[] := '{}';
BEGIN
    IF n % 512 <> 0 THEN
        RETURN false;
    END IF;
    WHILE pos < n LOOP
        hdr := substring(pkg FROM pos + 1 FOR 512);
        IF hdr = decode(repeat('00', 512), 'hex') THEN
            RETURN encode(substring(pkg FROM pos + 1), 'hex') ~ '^0*$';
        END IF;
        member := split_part(encode(substring(hdr FROM 1 FOR 100), 'escape'), E'\\000', 1);
        IF member NOT IN ('MANIFEST.json', 'MANIFEST.sig') OR member = ANY(seen)
           OR substring(hdr FROM 1 FOR 100) <> convert_to(member, 'UTF8') || decode(repeat('00', 100 - length(member)), 'hex')
           OR encode(substring(hdr FROM 101 FOR 56), 'hex') !~ '^(3[0-7]|20|00)*$'      -- mode uid gid size mtime chksum
           OR get_byte(hdr, 156) NOT IN (0, 48) OR get_byte(hdr, 124) >= 128
           OR encode(substring(hdr FROM 158 FOR 100), 'hex') !~ '^0*$'                -- linkname
           OR encode(substring(hdr FROM 258 FOR 8), 'hex') NOT IN ('0000000000000000', '7573746172003030', '7573746172202000')
           OR encode(substring(hdr FROM 266 FOR 64), 'hex') !~ '^0*$'                 -- uname gname
           OR encode(substring(hdr FROM 330 FOR 16), 'hex') !~ '^(3[0-7]|20|00)*$'    -- devmajor devminor
           OR encode(substring(hdr FROM 346 FOR 167), 'hex') !~ '^0*$' THEN             -- prefix and the rest
            RETURN false;
        END IF;
        seen := seen || member;
        size := 0;
        FOR i IN 124..134 LOOP
            c := get_byte(hdr, i);
            EXIT WHEN c NOT BETWEEN 48 AND 55;
            size := size * 8 + (c - 48);
        END LOOP;
        padded := ((size + 511) / 512) * 512;
        IF pos + 512 + padded > n THEN
            RETURN false;
        END IF;
        body := substring(pkg FROM pos + 513 FOR size::integer);
        IF encode(substring(pkg FROM pos + 513 + size::integer FOR (padded - size)::integer), 'hex') !~ '^0*$' THEN
            RETURN false;
        END IF;
        BEGIN
            IF member = 'MANIFEST.json' THEN
                IF manifest IS NULL OR convert_from(body, 'UTF8')::jsonb IS DISTINCT FROM manifest THEN
                    RETURN false;
                END IF;
            ELSIF convert_from(body, 'UTF8') !~ '^[A-Za-z0-9+/]{86}==$' THEN
                RETURN false;
            END IF;
        EXCEPTION WHEN others THEN
            RETURN false;
        END;
        pos := pos + 512 + padded::integer;
    END LOOP;
    RETURN true;
END $$;

-- A row whose content an erasure replaced carries its erasure in `erasure`. A marked row is never changed or deleted,
-- and the mark is set only by the owner role, in an UPDATE that clears the content of the row (never on insert, never
-- on a row that keeps its content). A safety net, not the trust boundary: the owner can disable it, and the chain shows that.
CREATE FUNCTION erasure_mark_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    cleared boolean := false;
BEGIN
    IF TG_OP = 'INSERT' THEN
        RAISE EXCEPTION 'a % row is not born erased (D89)', TG_TABLE_NAME;
    END IF;
    IF OLD.erasure IS NOT NULL THEN
        RAISE EXCEPTION 'an erased % row is never changed or removed (D89)', TG_TABLE_NAME;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    IF NOT pg_has_role(current_user, (SELECT relowner FROM pg_class WHERE oid = TG_RELID), 'USAGE') THEN
        RAISE EXCEPTION 'only the owner role marks a % row as erased (D89)', TG_TABLE_NAME;
    END IF;
    IF TG_TABLE_NAME = 'chunk' THEN
        cleared := NEW.text = '' AND NEW.tsv = ''::tsvector;
    ELSIF TG_TABLE_NAME = 'note' THEN
        cleared := NEW.body = '[erased]' AND NEW.tsv IS NULL AND NOT NEW.search AND NOT NEW.ai_input
                   AND NEW.options IS NULL AND NEW.choice IS NULL;
    ELSIF TG_TABLE_NAME = 'answer' THEN
        cleared := NEW.body IS NULL;
    ELSIF TG_TABLE_NAME = 'package_import' THEN
        cleared := erasure_package_has_no_content(NEW.package, NEW.manifest) AND NEW.findings = '[]'::jsonb AND NEW.diff IS NULL;
    ELSIF TG_TABLE_NAME = 'skill_frontmatter' THEN
        cleared := NEW.skills = '{}'::jsonb;
    ELSIF TG_TABLE_NAME = 'skill_scan' THEN
        cleared := NEW.findings = '[]'::jsonb;
    ELSIF TG_TABLE_NAME = 'runbook_feedback' THEN
        cleared := NEW.note IS NULL;
    END IF;
    IF NOT cleared THEN
        RAISE EXCEPTION 'the erasure mark of a % row is set only while its content is cleared (D89)', TG_TABLE_NAME;
    END IF;
    RETURN NEW;
END $$;

-- TRUNCATE does not run row triggers, so a table with marked rows refuses it.
CREATE FUNCTION erasure_mark_truncate() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    marked boolean;
BEGIN
    EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.%I WHERE erasure IS NOT NULL)', TG_TABLE_SCHEMA, TG_TABLE_NAME)
        INTO marked;
    IF marked THEN
        RAISE EXCEPTION 'a % with erased rows is never truncated (D89)', TG_TABLE_NAME;
    END IF;
    RETURN NULL;
END $$;

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['chunk', 'note', 'answer', 'package_import', 'skill_frontmatter', 'skill_scan',
                             'runbook_feedback'] LOOP
        -- runbook_feedback is dropped when empty (047); an installation that kept feedback keeps its table.
        CONTINUE WHEN to_regclass(t) IS NULL;
        EXECUTE format('ALTER TABLE %I ADD COLUMN erasure bigint REFERENCES erasure(seq)', t);
        EXECUTE format('CREATE TRIGGER erasure_mark_insert BEFORE INSERT ON %I FOR EACH ROW '
                       'WHEN (NEW.erasure IS NOT NULL) EXECUTE FUNCTION erasure_mark_guard()', t);
        EXECUTE format('CREATE TRIGGER erasure_mark_update BEFORE UPDATE ON %I FOR EACH ROW '
                       'WHEN (OLD.erasure IS NOT NULL OR NEW.erasure IS NOT NULL) '
                       'EXECUTE FUNCTION erasure_mark_guard()', t);
        EXECUTE format('CREATE TRIGGER erasure_mark_delete BEFORE DELETE ON %I FOR EACH ROW '
                       'WHEN (OLD.erasure IS NOT NULL) EXECUTE FUNCTION erasure_mark_guard()', t);
        EXECUTE format('CREATE TRIGGER erasure_mark_truncate BEFORE TRUNCATE ON %I FOR EACH STATEMENT '
                       'EXECUTE FUNCTION erasure_mark_truncate()', t);
    END LOOP;
END $$;
