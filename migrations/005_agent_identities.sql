-- F-9: tenant-owned agent identities for delegated capability authority.
-- Tenant-scoped with forced RLS, mirroring the other control-plane tables.
-- Idempotent: safe to re-run.

CREATE TABLE IF NOT EXISTS agent_identities (
    org_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    owner_user_id TEXT NOT NULL,
    allowed_capabilities JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    PRIMARY KEY (org_id, agent_id),
    CONSTRAINT agent_identities_org_id_nonempty CHECK (btrim(org_id) <> ''),
    CONSTRAINT agent_identities_agent_id_nonempty CHECK (btrim(agent_id) <> ''),
    CONSTRAINT agent_identities_owner_nonempty CHECK (btrim(owner_user_id) <> ''),
    CONSTRAINT agent_identities_capabilities_array
        CHECK (jsonb_typeof(allowed_capabilities) = 'array')
);

ALTER TABLE agent_identities ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_identities FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS agent_identities_tenant_isolation ON agent_identities;
CREATE POLICY agent_identities_tenant_isolation ON agent_identities
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));
