-- Append-only audit log (P2.7): who changed what, when and why.
CREATE TABLE audit_log (
    seq      bigserial   UNIQUE,  -- recording order: breaks ties between equal timestamps
    entry_id text        PRIMARY KEY,
    at       timestamptz NOT NULL,
    actor    text        NOT NULL,
    action   text        NOT NULL,
    subject  text        NOT NULL,
    details  jsonb       NOT NULL DEFAULT '{}',
    note     text        NOT NULL DEFAULT ''
);
CREATE INDEX audit_log_subject_at ON audit_log (subject, at DESC, seq DESC);
CREATE INDEX audit_log_at ON audit_log (at DESC, seq DESC);

-- Entries are never changed or removed.
CREATE FUNCTION audit_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only';
END;
$$;
CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_append_only();
