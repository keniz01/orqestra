-- Wave 3 (3B-E): remove the custom workflow engine after Temporal cutover.
--
-- Creates the Temporal step-result store (the idempotency-keyed persistence
-- behind GovernedActivities.execute_step), copies any surviving legacy
-- idempotency responses into it, then drops the four legacy reliability
-- tables. workflow_reports and control_tasks are retained business records.
-- Idempotent: safe to re-run after a partial application.

CREATE TABLE IF NOT EXISTS temporal_step_results (
    org_id TEXT NOT NULL,
    key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (org_id, key),
    CONSTRAINT temporal_step_results_org_id_nonempty CHECK (btrim(org_id) <> '')
);

CREATE INDEX IF NOT EXISTS temporal_step_results_org_key_idx
    ON temporal_step_results (org_id, key);

ALTER TABLE temporal_step_results ENABLE ROW LEVEL SECURITY;
ALTER TABLE temporal_step_results FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS temporal_step_results_tenant_isolation ON temporal_step_results;
CREATE POLICY temporal_step_results_tenant_isolation ON temporal_step_results
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

-- Preserve recorded step responses across the table rename.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_name = 'workflow_idempotency'
    ) THEN
        INSERT INTO temporal_step_results (org_id, key, request_hash, response_json, created_at)
        SELECT org_id, key, request_hash, response_json, created_at
        FROM workflow_idempotency
        ON CONFLICT (org_id, key) DO NOTHING;
    END IF;
END $$;

DROP TABLE IF EXISTS workflow_leases;
DROP TABLE IF EXISTS workflow_idempotency;
DROP TABLE IF EXISTS workflow_cancellations;
DROP TABLE IF EXISTS workflow_checkpoints;
