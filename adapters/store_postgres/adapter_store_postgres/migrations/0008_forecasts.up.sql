-- Published forecast runs (P8.8): each run kept whole as the forecast module's document,
-- never updated; the explorer, chat and scenarios read the latest per spec.
CREATE TABLE forecasts (
    run_id        uuid        PRIMARY KEY,
    spec_id       text        NOT NULL,
    version       text        NOT NULL,
    published_at  timestamptz NOT NULL,
    document      jsonb       NOT NULL,
    stored_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX forecasts_latest ON forecasts (spec_id, published_at DESC, run_id);
