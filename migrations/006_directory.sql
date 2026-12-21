-- SCIM-provisioned directory identities.
-- Tenant-scoped with forced RLS, mirroring the other control-plane tables.
-- Idempotent: safe to re-run.

CREATE TABLE IF NOT EXISTS directory_users (
    org_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    user_name TEXT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, user_id),
    CONSTRAINT directory_users_org_id_nonempty CHECK (btrim(org_id) <> ''),
    CONSTRAINT directory_users_user_id_nonempty CHECK (btrim(user_id) <> ''),
    CONSTRAINT directory_users_user_name_nonempty CHECK (btrim(user_name) <> ''),
    CONSTRAINT directory_users_version_positive CHECK (version > 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS directory_users_org_user_name_idx
    ON directory_users (org_id, user_name);

ALTER TABLE directory_users ENABLE ROW LEVEL SECURITY;
ALTER TABLE directory_users FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS directory_users_tenant_isolation ON directory_users;
CREATE POLICY directory_users_tenant_isolation ON directory_users
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));
