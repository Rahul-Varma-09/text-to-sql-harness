-- Login through the enterprise auth service (harness.auth.sessions): no users or passwords
-- are kept any more. People are recorded by pseudonym when they log in; sessions hold the
-- enterprise token server side under a hash of the session id.

DROP TABLE refresh_sessions;
DROP TABLE users;

CREATE TABLE users (
    user_id       text        PRIMARY KEY,
    display_name  text        NOT NULL,
    roles         text[]      NOT NULL,
    domains       text[]      NOT NULL DEFAULT '{}',
    last_login_at timestamptz NOT NULL
);

CREATE TABLE auth_sessions (
    id_hash          text        PRIMARY KEY,
    user_id          text        NOT NULL,
    login_id         text        NOT NULL,
    display_name     text        NOT NULL,
    profile          jsonb       NOT NULL,
    roles            text[]      NOT NULL,
    domains          text[]      NOT NULL DEFAULT '{}',
    granted_by       text        NOT NULL,
    token            text        NOT NULL,
    logged_in_at     timestamptz NOT NULL,
    last_used_at     timestamptz NOT NULL,
    refresh_at       timestamptz NOT NULL,
    refreshed_at     timestamptz,
    refreshing_until timestamptz,
    db_role          text,
    version          integer     NOT NULL DEFAULT 0 CHECK (version >= 0)
);
CREATE INDEX auth_sessions_last_used ON auth_sessions (last_used_at);

CREATE TABLE login_failures (
    key text        NOT NULL,
    at  timestamptz NOT NULL
);
CREATE INDEX login_failures_key_at ON login_failures (key, at);
