-- Append-only event log (P3.9): one stream per conversation (``session:<id>``), later the
-- task board (P6.9). ``seq`` is gap-free from 0 within a stream; memory replays a stream, or
-- its first events up to a sequence number, to rebuild the working set.
CREATE TABLE events (
    stream_id   text        NOT NULL,
    seq         integer     NOT NULL CHECK (seq >= 0),
    id          uuid        NOT NULL UNIQUE,
    type        text        NOT NULL,
    actor_id    text        NOT NULL,
    occurred_at timestamptz NOT NULL,
    payload     jsonb       NOT NULL DEFAULT '{}',
    trace_id    text,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (stream_id, seq)
);
CREATE INDEX events_type_occurred ON events (type, occurred_at);

-- Events are never changed or removed.
CREATE FUNCTION events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'events is append-only';
END;
$$;
CREATE TRIGGER events_append_only BEFORE UPDATE OR DELETE ON events
    FOR EACH ROW EXECUTE FUNCTION events_append_only();
