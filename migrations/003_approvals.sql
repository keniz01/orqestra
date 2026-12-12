-- Wave 3 (3C-F): PostgreSQL approval authority replacing the SQLite/in-memory
-- approval stores. Tenant-scoped with forced RLS, mirroring the other
-- control-plane tables. Idempotent: safe to re-run.

CREATE TABLE IF NOT EXISTS approval_requests (
    org_id TEXT NOT NULL,
    approval_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    capability TEXT NOT NULL,
    requester_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'expired')),
    approver_id TEXT,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    decided_at TIMESTAMPTZ,
    version INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (org_id, approval_id),
    CONSTRAINT approval_requests_org_id_nonempty CHECK (btrim(org_id) <> '')
);

CREATE INDEX IF NOT EXISTS approval_requests_org_approval_idx
    ON approval_requests (org_id, approval_id);

ALTER TABLE approval_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE approval_requests FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS approval_requests_tenant_isolation ON approval_requests;
CREATE POLICY approval_requests_tenant_isolation ON approval_requests
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));
