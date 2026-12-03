-- Users, refresh sessions and the app-role to database-role mapping (harness.auth).

CREATE TABLE users (
    user_id              text        PRIMARY KEY,
    email                text        NOT NULL CHECK (email = lower(email)),
    display_name         text        NOT NULL,
    password_hash        text        NOT NULL,
    roles                text[]      NOT NULL,
    domains              text[]      NOT NULL DEFAULT '{}',
    is_active            boolean     NOT NULL DEFAULT true,
    must_change_password boolean     NOT NULL DEFAULT false,
    failed_logins        integer     NOT NULL DEFAULT 0 CHECK (failed_logins >= 0),
    locked_until         timestamptz,
    last_login_at        timestamptz,
    created_at           timestamptz NOT NULL,
    updated_at           timestamptz NOT NULL
);
CREATE UNIQUE INDEX users_email_key ON users (email);

CREATE TABLE refresh_sessions (
    session_id  text        PRIMARY KEY,
    family_id   text        NOT NULL,
    user_id     text        NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
    token_hash  text        NOT NULL UNIQUE,
    issued_at   timestamptz NOT NULL,
    expires_at  timestamptz NOT NULL,
    revoked_at  timestamptz,
    replaced_by text
);
CREATE INDEX refresh_sessions_family ON refresh_sessions (family_id);
CREATE INDEX refresh_sessions_user ON refresh_sessions (user_id);

CREATE TABLE db_role_mappings (
    app_role text PRIMARY KEY,
    db_role  text NOT NULL
);
