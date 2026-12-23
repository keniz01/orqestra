-- SCIM-provisioned directory groups and tenant-local memberships.
-- Tenant-scoped with forced RLS; idempotent and safe to re-run.

CREATE TABLE IF NOT EXISTS directory_groups (
    org_id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, group_id),
    CONSTRAINT directory_groups_org_id_nonempty CHECK (btrim(org_id) <> ''),
    CONSTRAINT directory_groups_group_id_nonempty CHECK (btrim(group_id) <> ''),
    CONSTRAINT directory_groups_display_name_nonempty CHECK (btrim(display_name) <> ''),
    CONSTRAINT directory_groups_version_positive CHECK (version > 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS directory_groups_org_display_name_idx
    ON directory_groups (org_id, display_name);

CREATE TABLE IF NOT EXISTS directory_group_members (
    org_id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    PRIMARY KEY (org_id, group_id, user_id),
    FOREIGN KEY (org_id, group_id) REFERENCES directory_groups (org_id, group_id)
        ON DELETE CASCADE,
    FOREIGN KEY (org_id, user_id) REFERENCES directory_users (org_id, user_id)
        ON DELETE RESTRICT,
    CONSTRAINT directory_group_members_org_id_nonempty CHECK (btrim(org_id) <> ''),
    CONSTRAINT directory_group_members_group_id_nonempty CHECK (btrim(group_id) <> ''),
    CONSTRAINT directory_group_members_user_id_nonempty CHECK (btrim(user_id) <> '')
);

ALTER TABLE directory_groups ENABLE ROW LEVEL SECURITY;
ALTER TABLE directory_groups FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS directory_groups_tenant_isolation ON directory_groups;
CREATE POLICY directory_groups_tenant_isolation ON directory_groups
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

ALTER TABLE directory_group_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE directory_group_members FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS directory_group_members_tenant_isolation ON directory_group_members;
CREATE POLICY directory_group_members_tenant_isolation ON directory_group_members
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));
