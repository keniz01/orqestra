-- Saved workflow schedules executed by Temporal Schedules.
-- Tenant-scoped with forced RLS, mirroring the other control-plane tables.
-- Idempotent: safe to re-run.

CREATE TABLE IF NOT EXISTS workflow_schedules (
    org_id TEXT NOT NULL,
    schedule_id TEXT NOT NULL,
    owner_user_id TEXT NOT NULL,
    owner_roles JSONB NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('governed_read', 'operational_health')),
    goal TEXT,
    steps_json JSONB,
    cron_expression TEXT NOT NULL,
    time_zone TEXT NOT NULL DEFAULT 'UTC',
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, schedule_id),
    CONSTRAINT workflow_schedules_org_id_nonempty CHECK (btrim(org_id) <> ''),
    CONSTRAINT workflow_schedules_schedule_id_nonempty CHECK (btrim(schedule_id) <> ''),
    CONSTRAINT workflow_schedules_owner_nonempty CHECK (btrim(owner_user_id) <> ''),
    CONSTRAINT workflow_schedules_cron_nonempty CHECK (btrim(cron_expression) <> ''),
    CONSTRAINT workflow_schedules_version_positive CHECK (version > 0),
    CONSTRAINT workflow_schedules_payload CHECK (
        (kind = 'governed_read' AND goal IS NOT NULL AND steps_json IS NOT NULL)
        OR (kind = 'operational_health' AND goal IS NULL AND steps_json IS NULL)
    )
);

ALTER TABLE workflow_schedules ENABLE ROW LEVEL SECURITY;
ALTER TABLE workflow_schedules FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS workflow_schedules_tenant_isolation ON workflow_schedules;
CREATE POLICY workflow_schedules_tenant_isolation ON workflow_schedules
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));
