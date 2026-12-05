CREATE EXTENSION IF NOT EXISTS pgaudit;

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

ALTER TABLE control_tasks ENABLE ROW LEVEL SECURITY;
ALTER TABLE control_tasks FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS control_tasks_tenant_isolation ON control_tasks;
CREATE POLICY control_tasks_tenant_isolation ON control_tasks
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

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

ALTER TABLE governance_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE governance_events FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS governance_events_tenant_isolation ON governance_events;
CREATE POLICY governance_events_tenant_isolation ON governance_events
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

CREATE OR REPLACE FUNCTION prevent_governance_event_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'governance_events is append-only'
        USING ERRCODE = 'insufficient_privilege';
END;
$$;

DROP TRIGGER IF EXISTS governance_events_append_only ON governance_events;
CREATE TRIGGER governance_events_append_only
    BEFORE UPDATE OR DELETE ON governance_events
    FOR EACH ROW
    EXECUTE FUNCTION prevent_governance_event_mutation();

CREATE TABLE IF NOT EXISTS workflow_leases (
    org_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    lease_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    version INTEGER NOT NULL,
    PRIMARY KEY (org_id, workflow_id),
    CONSTRAINT workflow_leases_org_id_nonempty CHECK (btrim(org_id) <> '')
);

CREATE TABLE IF NOT EXISTS workflow_idempotency (
    org_id TEXT NOT NULL,
    key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (org_id, key),
    CONSTRAINT workflow_idempotency_org_id_nonempty CHECK (btrim(org_id) <> '')
);

CREATE TABLE IF NOT EXISTS workflow_cancellations (
    org_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    requested_at TIMESTAMPTZ NOT NULL,
    version INTEGER NOT NULL,
    PRIMARY KEY (org_id, workflow_id),
    CONSTRAINT workflow_cancellations_org_id_nonempty CHECK (btrim(org_id) <> '')
);

CREATE TABLE IF NOT EXISTS workflow_checkpoints (
    org_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    checkpoint_id TEXT NOT NULL,
    state_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (org_id, workflow_id, version),
    CONSTRAINT workflow_checkpoints_org_id_nonempty CHECK (btrim(org_id) <> '')
);

ALTER TABLE workflow_leases
    ADD COLUMN IF NOT EXISTS org_id TEXT;
ALTER TABLE workflow_idempotency
    ADD COLUMN IF NOT EXISTS org_id TEXT;
ALTER TABLE workflow_cancellations
    ADD COLUMN IF NOT EXISTS org_id TEXT;
ALTER TABLE workflow_checkpoints
    ADD COLUMN IF NOT EXISTS org_id TEXT;

DO $$
DECLARE
    table_name TEXT;
    has_unowned_rows BOOLEAN;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'workflow_leases',
        'workflow_idempotency',
        'workflow_cancellations',
        'workflow_checkpoints'
    ] LOOP
        EXECUTE format(
            'SELECT EXISTS (
                 SELECT 1 FROM %I.%I
                 WHERE org_id IS NULL OR btrim(org_id) = ''''
             )',
            current_schema(),
            table_name
        ) INTO has_unowned_rows;
        IF has_unowned_rows THEN
            RAISE EXCEPTION
                'Cannot enable tenant isolation for %. Existing rows need explicit org_id ownership.',
                table_name
                USING ERRCODE = 'check_violation';
        END IF;
        EXECUTE format(
            'ALTER TABLE %I.%I ALTER COLUMN org_id SET NOT NULL',
            current_schema(),
            table_name
        );
    END LOOP;
END
$$;

DO $$
DECLARE
    table_name TEXT;
    constraint_name TEXT;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'workflow_leases',
        'workflow_idempotency',
        'workflow_cancellations',
        'workflow_checkpoints'
    ] LOOP
        constraint_name := table_name || '_org_id_nonempty';
        IF NOT EXISTS (
            SELECT 1
            FROM pg_catalog.pg_constraint AS constraint_row
            WHERE constraint_row.conrelid =
                format('%I.%I', current_schema(), table_name)::regclass
              AND constraint_row.conname = constraint_name
        ) THEN
            EXECUTE format(
                'ALTER TABLE %I.%I ADD CONSTRAINT %I CHECK (btrim(org_id) <> '''')',
                current_schema(),
                table_name,
                constraint_name
            );
        END IF;
    END LOOP;
END
$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint AS constraint_row
        JOIN pg_class AS table_row ON table_row.oid = constraint_row.conrelid
        WHERE table_row.relname = 'workflow_leases'
          AND constraint_row.contype = 'p'
          AND pg_get_constraintdef(constraint_row.oid) =
              'PRIMARY KEY (org_id, workflow_id)'
    ) THEN
        ALTER TABLE workflow_leases DROP CONSTRAINT IF EXISTS workflow_leases_pkey;
        ALTER TABLE workflow_leases
            ADD CONSTRAINT workflow_leases_pkey PRIMARY KEY (org_id, workflow_id);
    END IF;
END
$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint AS constraint_row
        JOIN pg_class AS table_row ON table_row.oid = constraint_row.conrelid
        WHERE table_row.relname = 'workflow_idempotency'
          AND constraint_row.contype = 'p'
          AND pg_get_constraintdef(constraint_row.oid) =
              'PRIMARY KEY (org_id, key)'
    ) THEN
        ALTER TABLE workflow_idempotency DROP CONSTRAINT IF EXISTS workflow_idempotency_pkey;
        ALTER TABLE workflow_idempotency
            ADD CONSTRAINT workflow_idempotency_pkey PRIMARY KEY (org_id, key);
    END IF;
END
$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint AS constraint_row
        JOIN pg_class AS table_row ON table_row.oid = constraint_row.conrelid
        WHERE table_row.relname = 'workflow_cancellations'
          AND constraint_row.contype = 'p'
          AND pg_get_constraintdef(constraint_row.oid) =
              'PRIMARY KEY (org_id, workflow_id)'
    ) THEN
        ALTER TABLE workflow_cancellations DROP CONSTRAINT IF EXISTS workflow_cancellations_pkey;
        ALTER TABLE workflow_cancellations
            ADD CONSTRAINT workflow_cancellations_pkey PRIMARY KEY (org_id, workflow_id);
    END IF;
END
$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint AS constraint_row
        JOIN pg_class AS table_row ON table_row.oid = constraint_row.conrelid
        WHERE table_row.relname = 'workflow_checkpoints'
          AND constraint_row.contype = 'p'
          AND pg_get_constraintdef(constraint_row.oid) =
              'PRIMARY KEY (org_id, workflow_id, version)'
    ) THEN
        ALTER TABLE workflow_checkpoints DROP CONSTRAINT IF EXISTS workflow_checkpoints_pkey;
        ALTER TABLE workflow_checkpoints
            ADD CONSTRAINT workflow_checkpoints_pkey
                PRIMARY KEY (org_id, workflow_id, version);
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS workflow_leases_org_workflow_idx
    ON workflow_leases (org_id, workflow_id);
CREATE INDEX IF NOT EXISTS workflow_idempotency_org_key_idx
    ON workflow_idempotency (org_id, key);
CREATE INDEX IF NOT EXISTS workflow_cancellations_org_workflow_idx
    ON workflow_cancellations (org_id, workflow_id);
CREATE INDEX IF NOT EXISTS workflow_checkpoints_org_workflow_idx
    ON workflow_checkpoints (org_id, workflow_id, version);

ALTER TABLE workflow_leases ENABLE ROW LEVEL SECURITY;
ALTER TABLE workflow_leases FORCE ROW LEVEL SECURITY;
ALTER TABLE workflow_idempotency ENABLE ROW LEVEL SECURITY;
ALTER TABLE workflow_idempotency FORCE ROW LEVEL SECURITY;
ALTER TABLE workflow_cancellations ENABLE ROW LEVEL SECURITY;
ALTER TABLE workflow_cancellations FORCE ROW LEVEL SECURITY;
ALTER TABLE workflow_checkpoints ENABLE ROW LEVEL SECURITY;
ALTER TABLE workflow_checkpoints FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS workflow_leases_tenant_isolation ON workflow_leases;
CREATE POLICY workflow_leases_tenant_isolation ON workflow_leases
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

DROP POLICY IF EXISTS workflow_idempotency_tenant_isolation ON workflow_idempotency;
CREATE POLICY workflow_idempotency_tenant_isolation ON workflow_idempotency
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

DROP POLICY IF EXISTS workflow_cancellations_tenant_isolation ON workflow_cancellations;
CREATE POLICY workflow_cancellations_tenant_isolation ON workflow_cancellations
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

DROP POLICY IF EXISTS workflow_checkpoints_tenant_isolation ON workflow_checkpoints;
CREATE POLICY workflow_checkpoints_tenant_isolation ON workflow_checkpoints
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

CREATE TABLE IF NOT EXISTS workflow_reports (
    org_id TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    report_json JSONB NOT NULL,
    PRIMARY KEY (org_id, trace_id)
);

ALTER TABLE workflow_reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE workflow_reports FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS workflow_reports_tenant_isolation ON workflow_reports;
CREATE POLICY workflow_reports_tenant_isolation ON workflow_reports
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS memory_records (
    memory_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    content TEXT NOT NULL,
    classification TEXT NOT NULL,
    retention_policy TEXT NOT NULL,
    expires_at TIMESTAMPTZ,
    provenance_source TEXT NOT NULL,
    provenance_source_id TEXT NOT NULL,
    provenance_recorded_by TEXT NOT NULL,
    provenance_reason TEXT NOT NULL,
    owner_user_id TEXT,
    metadata_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    embedding_model TEXT NOT NULL DEFAULT 'text-embedding-3-small',
    embedding_dimensions INTEGER NOT NULL DEFAULT 1536,
    embedding_status TEXT NOT NULL DEFAULT 'pending',
    embedding vector(1536),
    embedding_updated_at TIMESTAMPTZ,
    CHECK (embedding_dimensions = 1536),
    CHECK (embedding_status IN ('pending', 'ready', 'failed')),
    CHECK (
        (embedding_status = 'ready' AND embedding IS NOT NULL)
        OR (embedding_status <> 'ready')
    )
);
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'memory_records'::regclass
          AND conname = 'memory_records_scope_valid'
    ) THEN
        ALTER TABLE memory_records
            ADD CONSTRAINT memory_records_scope_valid CHECK (
                (scope = 'tenant' AND scope_id = org_id)
                OR (scope = 'user' AND owner_user_id IS NOT NULL AND scope_id = owner_user_id)
                OR (scope = 'task' AND owner_user_id IS NOT NULL AND scope_id <> '')
            );
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'memory_records'::regclass
          AND conname = 'memory_records_classification_valid'
    ) THEN
        ALTER TABLE memory_records
            ADD CONSTRAINT memory_records_classification_valid
            CHECK (classification IN ('public', 'internal', 'confidential', 'restricted'));
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'memory_records'::regclass
          AND conname = 'memory_records_retention_valid'
    ) THEN
        ALTER TABLE memory_records
            ADD CONSTRAINT memory_records_retention_valid CHECK (
                retention_policy IN ('ephemeral', 'task', 'standard', 'long_term')
                AND (
                    retention_policy IN ('standard', 'long_term')
                    OR expires_at IS NOT NULL
                )
            );
    END IF;
END
$$;
CREATE INDEX IF NOT EXISTS memory_records_org_scope_idx
    ON memory_records (org_id, scope, scope_id);
CREATE INDEX IF NOT EXISTS memory_records_org_expiry_idx
    ON memory_records (org_id, expires_at);
CREATE INDEX IF NOT EXISTS memory_records_embedding_idx
    ON memory_records USING hnsw (embedding vector_cosine_ops)
    WHERE embedding_status = 'ready';

CREATE TABLE IF NOT EXISTS catalog_sources (
    org_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    metadata_json JSONB NOT NULL,
    classification INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (org_id, source_id)
);
ALTER TABLE catalog_sources
    DROP CONSTRAINT IF EXISTS catalog_sources_classification_valid;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'catalog_sources'::regclass
          AND conname = 'catalog_sources_classification_valid'
    ) THEN
        ALTER TABLE catalog_sources
            ADD CONSTRAINT catalog_sources_classification_valid
            CHECK (classification BETWEEN 0 AND 3);
    END IF;
END
$$;
CREATE INDEX IF NOT EXISTS catalog_sources_org_classification_idx
    ON catalog_sources (org_id, classification);

CREATE TABLE IF NOT EXISTS semantic_facts (
    org_id TEXT NOT NULL,
    fact_type TEXT NOT NULL,
    fact_id TEXT NOT NULL,
    classification INTEGER NOT NULL,
    fact_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (org_id, fact_type, fact_id)
);
ALTER TABLE semantic_facts
    DROP CONSTRAINT IF EXISTS semantic_facts_classification_valid;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'semantic_facts'::regclass
          AND conname = 'semantic_facts_classification_valid'
    ) THEN
        ALTER TABLE semantic_facts
            ADD CONSTRAINT semantic_facts_classification_valid
            CHECK (classification BETWEEN 0 AND 3);
    END IF;
END
$$;
CREATE INDEX IF NOT EXISTS semantic_facts_org_type_idx
    ON semantic_facts (org_id, fact_type, classification);

CREATE TABLE IF NOT EXISTS catalog_embeddings (
    org_id TEXT NOT NULL,
    object_type TEXT NOT NULL,
    object_id TEXT NOT NULL,
    text TEXT NOT NULL,
    classification INTEGER NOT NULL,
    embedding_model TEXT NOT NULL DEFAULT 'text-embedding-3-small',
    embedding_dimensions INTEGER NOT NULL DEFAULT 1536,
    embedding_status TEXT NOT NULL DEFAULT 'pending',
    embedding vector(1536),
    updated_at TIMESTAMPTZ NOT NULL,
    CHECK (embedding_dimensions = 1536),
    CHECK (embedding_status IN ('pending', 'ready', 'failed')),
    CHECK (
        (embedding_status = 'ready' AND embedding IS NOT NULL)
        OR (embedding_status <> 'ready')
    ),
    PRIMARY KEY (org_id, object_type, object_id)
);
ALTER TABLE catalog_embeddings
    DROP CONSTRAINT IF EXISTS catalog_embeddings_classification_valid;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'catalog_embeddings'::regclass
          AND conname = 'catalog_embeddings_classification_valid'
    ) THEN
        ALTER TABLE catalog_embeddings
            ADD CONSTRAINT catalog_embeddings_classification_valid
            CHECK (classification BETWEEN 0 AND 3);
    END IF;
END
$$;
CREATE INDEX IF NOT EXISTS catalog_embeddings_org_classification_idx
    ON catalog_embeddings (org_id, classification);
CREATE INDEX IF NOT EXISTS catalog_embeddings_vector_idx
    ON catalog_embeddings USING hnsw (embedding vector_cosine_ops)
    WHERE embedding_status = 'ready';

CREATE TABLE IF NOT EXISTS embedding_jobs (
    job_id BIGSERIAL PRIMARY KEY,
    org_id TEXT NOT NULL,
    object_type TEXT NOT NULL,
    object_id TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT 'text-embedding-3-small',
    dimensions INTEGER NOT NULL DEFAULT 1536,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    UNIQUE (org_id, object_type, object_id, model),
    CHECK (dimensions = 1536),
    CHECK (status IN ('pending', 'processing', 'completed', 'failed'))
);
CREATE INDEX IF NOT EXISTS embedding_jobs_status_idx
    ON embedding_jobs (status, updated_at);

ALTER TABLE memory_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE memory_records FORCE ROW LEVEL SECURITY;
ALTER TABLE catalog_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE catalog_sources FORCE ROW LEVEL SECURITY;
ALTER TABLE semantic_facts ENABLE ROW LEVEL SECURITY;
ALTER TABLE semantic_facts FORCE ROW LEVEL SECURITY;
ALTER TABLE catalog_embeddings ENABLE ROW LEVEL SECURITY;
ALTER TABLE catalog_embeddings FORCE ROW LEVEL SECURITY;
ALTER TABLE embedding_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE embedding_jobs FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS memory_records_tenant_isolation ON memory_records;
CREATE POLICY memory_records_tenant_isolation ON memory_records
    USING (
        org_id = current_setting('app.org_id', true)
        AND scope_id = current_setting('app.memory_scope_id', true)
    )
    WITH CHECK (
        org_id = current_setting('app.org_id', true)
        AND scope_id = current_setting('app.memory_scope_id', true)
    );

DROP POLICY IF EXISTS catalog_sources_tenant_isolation ON catalog_sources;
CREATE POLICY catalog_sources_tenant_isolation ON catalog_sources
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

DROP POLICY IF EXISTS semantic_facts_tenant_isolation ON semantic_facts;
CREATE POLICY semantic_facts_tenant_isolation ON semantic_facts
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

DROP POLICY IF EXISTS catalog_embeddings_tenant_isolation ON catalog_embeddings;
CREATE POLICY catalog_embeddings_tenant_isolation ON catalog_embeddings
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));

DROP POLICY IF EXISTS embedding_jobs_tenant_isolation ON embedding_jobs;
CREATE POLICY embedding_jobs_tenant_isolation ON embedding_jobs
    USING (org_id = current_setting('app.org_id', true))
    WITH CHECK (org_id = current_setting('app.org_id', true));
