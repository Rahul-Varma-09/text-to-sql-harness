-- The skills registry (P9.1): every registered version of every skill, kept whole in
-- ``record`` (its SKILL.md, content hash, status, eval scores). One active version per skill,
-- enforced here as well as in code.
CREATE TABLE skill_versions (
    name           text        NOT NULL,
    version        text        NOT NULL,
    content_hash   text        NOT NULL,
    status         text        NOT NULL,
    registered_at  timestamptz NOT NULL,
    record         jsonb       NOT NULL,
    PRIMARY KEY (name, version)
);
CREATE UNIQUE INDEX skill_versions_one_active ON skill_versions (name) WHERE status = 'active';
