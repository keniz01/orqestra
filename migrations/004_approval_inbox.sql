-- Approval inbox: tenant-scoped pending listing ordered by creation time.
-- Idempotent: safe to re-run after a partial application.

CREATE INDEX IF NOT EXISTS approval_requests_org_status_created_idx
    ON approval_requests (org_id, status, created_at DESC);
