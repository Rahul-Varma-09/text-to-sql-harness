-- Knowledge catalog: sources, ingest runs, objects, columns, profiles, and versioned
-- artifacts with their evidence (harness.core.ports.catalog).

CREATE TABLE catalog_sources (
    source_id    text        PRIMARY KEY,
    engine       text        NOT NULL,
    display_name text        NOT NULL,
    description  text        NOT NULL DEFAULT '',
    created_at   timestamptz NOT NULL,
    updated_at   timestamptz NOT NULL
);

CREATE TABLE ingest_runs (
    run_id      text        PRIMARY KEY,
    source_id   text        NOT NULL REFERENCES catalog_sources (source_id) ON DELETE CASCADE,
    started_at  timestamptz NOT NULL,
    finished_at timestamptz,
    status      text        NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
    schema_hash text,
    stats       jsonb       NOT NULL DEFAULT '{}',
    error       text
);
CREATE INDEX ingest_runs_latest ON ingest_runs (source_id, started_at DESC);

CREATE TABLE catalog_objects (
    object_id      text        PRIMARY KEY,
    source_id      text        NOT NULL REFERENCES catalog_sources (source_id) ON DELETE CASCADE,
    namespace      text        NOT NULL,
    name           text        NOT NULL,
    kind           text        NOT NULL,
    comment        text        NOT NULL DEFAULT '',
    primary_key    text[]      NOT NULL DEFAULT '{}',
    sort_key       text[]      NOT NULL DEFAULT '{}',
    partition_key  text[]      NOT NULL DEFAULT '{}',
    estimated_rows bigint,
    object_hash    text        NOT NULL,
    first_seen_run text        NOT NULL REFERENCES ingest_runs (run_id),
    last_seen_run  text        NOT NULL REFERENCES ingest_runs (run_id),
    removed_in_run text        REFERENCES ingest_runs (run_id),
    UNIQUE (source_id, namespace, name)
);

CREATE TABLE catalog_columns (
    object_id   text    NOT NULL REFERENCES catalog_objects (object_id) ON DELETE CASCADE,
    ordinal     integer NOT NULL,
    name        text    NOT NULL,
    native_type text    NOT NULL,
    nullable    boolean NOT NULL,
    comment     text    NOT NULL DEFAULT '',
    PRIMARY KEY (object_id, ordinal),
    UNIQUE (object_id, name)
);

CREATE TABLE column_profiles (
    object_id   text        NOT NULL REFERENCES catalog_objects (object_id) ON DELETE CASCADE,
    column_name text        NOT NULL,
    run_id      text        NOT NULL REFERENCES ingest_runs (run_id),
    profile     jsonb       NOT NULL,
    profiled_at timestamptz NOT NULL,
    PRIMARY KEY (object_id, column_name)
);

CREATE TABLE artifacts (
    artifact_id  text             PRIMARY KEY,
    source_id    text             NOT NULL REFERENCES catalog_sources (source_id) ON DELETE CASCADE,
    kind         text             NOT NULL,
    subject      text             NOT NULL,
    payload      jsonb            NOT NULL,
    status       text             NOT NULL CHECK (status IN (
                     'proposed', 'auto_accepted', 'provisional', 'review', 'hidden',
                     'approved', 'rejected')),
    confidence   double precision CHECK (confidence BETWEEN 0 AND 1),
    impact       double precision CHECK (impact >= 0),
    version      integer          NOT NULL CHECK (version >= 1),
    content_hash text             NOT NULL,
    created_at   timestamptz      NOT NULL,
    updated_at   timestamptz      NOT NULL,
    updated_by   text             NOT NULL,
    UNIQUE (source_id, kind, subject)
);
CREATE INDEX artifacts_by_status ON artifacts (source_id, status);

CREATE TABLE artifact_revisions (
    artifact_id  text             NOT NULL REFERENCES artifacts (artifact_id) ON DELETE CASCADE,
    version      integer          NOT NULL,
    payload      jsonb            NOT NULL,
    status       text             NOT NULL,
    confidence   double precision,
    impact       double precision,
    content_hash text             NOT NULL,
    changed_at   timestamptz      NOT NULL,
    changed_by   text             NOT NULL,
    reason       text             NOT NULL DEFAULT '',
    PRIMARY KEY (artifact_id, version)
);

CREATE TABLE artifact_evidence (
    artifact_id text             NOT NULL,
    version     integer          NOT NULL,
    ordinal     integer          NOT NULL,
    kind        text             NOT NULL,
    score       double precision NOT NULL CHECK (score BETWEEN 0 AND 1),
    details     jsonb            NOT NULL DEFAULT '{}',
    observed_at timestamptz      NOT NULL,
    run_id      text,
    PRIMARY KEY (artifact_id, version, ordinal),
    FOREIGN KEY (artifact_id, version)
        REFERENCES artifact_revisions (artifact_id, version) ON DELETE CASCADE
);
