-- Live notifications (P6.9): every event appended is announced on channel ``t2s_events`` as
-- "<stream_id> <seq>", delivered when its transaction commits, so listeners in any process
-- (the task board) learn of it at once and read the event from the table.
CREATE FUNCTION events_notify() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('t2s_events', NEW.stream_id || ' ' || NEW.seq);
    RETURN NULL;
END;
$$;
CREATE TRIGGER events_notify AFTER INSERT ON events
    FOR EACH ROW EXECUTE FUNCTION events_notify();
