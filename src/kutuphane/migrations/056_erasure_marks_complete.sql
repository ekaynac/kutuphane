-- D89 (#271, S2): a record of an erasure and the marks of what it names are committed together or not at all.
-- The state "an erasure item names a digest (a note, an answer, an import) but a row that it covers is not marked
-- with its erasure" can never be committed, so a reader that uses the mark (search, vectors, passage reads) and a
-- reader that uses the record (a file read, a package, a re-entry) always agree. The check runs at COMMIT, after the
-- owner has inserted the record, the item and the marks in one transaction. A safety net, not the trust boundary: the
-- owner can disable it, and `erase verify` shows the record. Additive: a new function and a trigger, no column.
--   digest: every `chunk` of a version that lists the digest is marked with the record of the item.
--   note, answer, import: the row with that id, when it exists, is marked with it.
CREATE FUNCTION erasure_marks_complete() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    open_rows bigint;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('kutuphane-erasure', 0));  -- see the note below
    IF NEW.kind = 'digest' THEN
        SELECT count(*) INTO open_rows
          FROM content_version v CROSS JOIN LATERAL jsonb_array_elements(v.manifest) m
          JOIN chunk c ON c.book = v.book AND c.content_id = v.id AND c.path = m.value->>'path'
         WHERE m.value->>'sha256' = NEW.ref AND c.erasure IS DISTINCT FROM NEW.erasure;
        SELECT open_rows + count(*) INTO open_rows FROM package_import p
         WHERE p.manifest @> jsonb_build_object('files', jsonb_build_array(jsonb_build_object('sha256', NEW.ref)))
           AND p.erasure IS DISTINCT FROM NEW.erasure;
    ELSIF NEW.kind = 'note' THEN
        SELECT count(*) INTO open_rows FROM note WHERE id = NEW.ref AND erasure IS DISTINCT FROM NEW.erasure;
    ELSIF NEW.kind = 'answer' THEN
        SELECT count(*) INTO open_rows FROM answer WHERE id = NEW.ref AND erasure IS DISTINCT FROM NEW.erasure;
    ELSE
        SELECT count(*) INTO open_rows FROM package_import WHERE id::text = NEW.ref
           AND erasure IS DISTINCT FROM NEW.erasure;
    END IF;
    IF open_rows > 0 THEN
        RAISE EXCEPTION 'erasure item % % covers % row(s) that are not marked with its erasure (D89)',
            NEW.kind, NEW.ref, open_rows USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER erasure_marks_complete AFTER INSERT ON erasure_item
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION erasure_marks_complete();

-- The other direction, for a write that raced an erasure: a row that is born after (or while) a record names its
-- digest or id is refused at ITS commit. A publication that passed the check of `catalog.publish` before the record
-- was committed cannot store the bytes (blob), the passages of the file (chunk) or the text of the note again.
-- With the check above, whichever of the two commits second fails and can be run again.
CREATE FUNCTION erasure_no_reentry() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    again boolean;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('kutuphane-erasure', 0));  -- see the note below
    IF TG_TABLE_NAME = 'blob' THEN
        again := EXISTS (SELECT 1 FROM erasure_item WHERE kind = 'digest' AND ref = NEW.sha256);
    ELSIF TG_TABLE_NAME = 'note' THEN
        again := EXISTS (SELECT 1 FROM erasure_item WHERE kind = 'note' AND ref = NEW.id);
    ELSIF TG_TABLE_NAME = 'package_import' THEN
        again := NEW.manifest IS NOT NULL AND EXISTS (SELECT 1 FROM erasure_item i WHERE i.kind = 'digest'
                   AND NEW.manifest @> jsonb_build_object('files', jsonb_build_array(jsonb_build_object('sha256', i.ref))));
    ELSE
        again := EXISTS (SELECT 1 FROM erasure_item i JOIN content_version v
                           ON v.book = NEW.book AND v.id = NEW.content_id
                          AND v.manifest @> jsonb_build_array(jsonb_build_object('path', NEW.path, 'sha256', i.ref))
                         WHERE i.kind = 'digest');
    END IF;
    IF again THEN
        RAISE EXCEPTION 'a % row of erased content is not stored again (D89)', TG_TABLE_NAME
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER erasure_no_reentry AFTER INSERT ON blob
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION erasure_no_reentry();
CREATE CONSTRAINT TRIGGER erasure_no_reentry AFTER INSERT ON chunk
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION erasure_no_reentry();
CREATE CONSTRAINT TRIGGER erasure_no_reentry AFTER INSERT ON note
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION erasure_no_reentry();
CREATE CONSTRAINT TRIGGER erasure_no_reentry AFTER INSERT ON package_import
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION erasure_no_reentry();

-- Both checks run at COMMIT, so two transactions that commit at the same moment could each miss the uncommitted rows
-- of the other. Every check therefore takes one transaction-level advisory lock first, and each statement after it sees
-- what the transaction before it committed. `erase run` (S3) and `packages.receive` take the same lock.
