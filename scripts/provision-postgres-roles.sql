\set ON_ERROR_STOP on

-- Run this script as a deployment administrator after applying the migrations
-- in migrations/ (001 then 002).
-- It is intentionally not executed by application startup.
DO $$
BEGIN
    CREATE ROLE orqestra_tenant_readonly NOLOGIN;
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;
DO $$
BEGIN
    CREATE ROLE orqestra_control_runtime NOLOGIN;
EXCEPTION
    WHEN duplicate_object THEN NULL;
END
$$;

SELECT format(
    'GRANT CONNECT ON DATABASE %I TO orqestra_tenant_readonly',
    current_database()
) \gexec
GRANT USAGE ON SCHEMA public TO orqestra_tenant_readonly;
GRANT SELECT ON
    memory_records,
    catalog_sources,
    semantic_facts,
    catalog_embeddings
TO orqestra_tenant_readonly;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT ON TABLES TO orqestra_tenant_readonly;

SELECT format(
    'GRANT CONNECT ON DATABASE %I TO orqestra_control_runtime',
    current_database()
) \gexec
GRANT USAGE ON SCHEMA public TO orqestra_control_runtime;
GRANT SELECT, INSERT, UPDATE ON
    control_tasks,
    approval_requests,
    temporal_step_results,
    workflow_reports,
    memory_records,
    catalog_sources,
    semantic_facts,
    catalog_embeddings,
    embedding_jobs
TO orqestra_control_runtime;
GRANT SELECT, INSERT, UPDATE ON
    tenant_database_bindings,
    tenant_binding_events
TO orqestra_control_runtime;
GRANT SELECT, INSERT ON governance_events TO orqestra_control_runtime;
GRANT SELECT, INSERT, UPDATE ON agent_identities TO orqestra_control_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON
    directory_users,
    directory_groups,
    directory_group_members,
    workflow_schedules
TO orqestra_control_runtime;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public
    TO orqestra_control_runtime;
