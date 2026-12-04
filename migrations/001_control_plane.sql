CREATE TABLE IF NOT EXISTS control_tasks (
    task_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    owner_json JSONB NOT NULL,
    goal TEXT NOT NULL,
    steps_json JSONB NOT NULL,
    status TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS control_tasks_org_task_idx
    ON control_tasks (org_id, task_id);

CREATE TABLE IF NOT EXISTS governance_events (
    sequence BIGSERIAL PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    org_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor_user_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL,
    task_id TEXT,
    approval_id TEXT,
    capability TEXT,
    payload_json JSONB NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    prev_audit_hash TEXT NOT NULL DEFAULT '',
    audit_hash TEXT NOT NULL DEFAULT ''
);
ALTER TABLE governance_events
    ADD COLUMN IF NOT EXISTS prev_audit_hash TEXT NOT NULL DEFAULT '';
ALTER TABLE governance_events
    ADD COLUMN IF NOT EXISTS audit_hash TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS governance_events_org_task_idx
    ON governance_events (org_id, task_id, sequence);

CREATE TABLE IF NOT EXISTS workflow_leases (
    workflow_id TEXT PRIMARY KEY,
    lease_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_idempotency (
    key TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL,
    response_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_cancellations (
    workflow_id TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    requested_at TIMESTAMPTZ NOT NULL,
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_checkpoints (
    workflow_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    checkpoint_id TEXT NOT NULL,
    state_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (workflow_id, version)
);

CREATE TABLE IF NOT EXISTS workflow_reports (
    org_id TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    report_json JSONB NOT NULL,
    PRIMARY KEY (org_id, trace_id)
);
