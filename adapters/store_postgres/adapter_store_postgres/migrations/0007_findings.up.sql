-- The insights store (P7.1). A finding is kept once per fingerprint (kind, detector, domain,
-- metrics, segment, key): found again, it is updated in place. ``body`` is the whole finding;
-- the other columns are what the inbox filters and ranks by (see harness.core.rank_key).
CREATE TABLE findings (
    id              uuid        PRIMARY KEY,
    fingerprint     text        NOT NULL UNIQUE,
    kind            text        NOT NULL,
    category        text        NOT NULL,
    domain          text        NOT NULL,
    status          text        NOT NULL,
    verdict         text,
    impact_amount   numeric,
    confidence      double precision NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    detected_at     timestamptz NOT NULL,
    body            jsonb       NOT NULL,
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX findings_inbox ON findings (status, category, domain);
