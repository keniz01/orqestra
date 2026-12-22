from __future__ import annotations

import asyncio
import os
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest

from connector_execution import (
    AsyncPostgresConnector,
    CancellationToken,
    ConnectorBinding,
    ConnectorIdentity,
    EgressPolicy,
    SecretReference,
)
from connector_execution.contracts import BoundExecutionRequest, ExecutionRequest
from control_api.schedules import PostgresScheduleRepository, ScheduleKind, WorkflowSchedule
from execution_kernel import DirectoryConflict, Principal
from governed_orchestrator import PostgresControlPlaneStore
from memory_service import (
    MemoryClassification,
    MemoryNotFound,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    PostgresMemoryStore,
    RetentionClass,
)
from semantic_catalog import (
    Classification,
    DataSourceMetadata,
    PostgresCatalogEmbeddingIndex,
    PostgresSemanticCatalog,
    SourceKind,
)


pytestmark = pytest.mark.live


class _TestSecretResolver:
    async def resolve(self, reference):
        assert reference.name == "connectors/org-1/analytics"
        return {"user": "orqestra_test", "password": "orqestra_test_password"}


def _dsn() -> str:
    value = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not value:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    return value


def test_pgaudit_is_loaded_and_configured():
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    with psycopg.connect(dsn) as connection:
        extension = connection.execute(
            "SELECT 1 FROM pg_extension WHERE extname = 'pgaudit'"
        ).fetchone()
        preload = connection.execute(
            "SELECT current_setting('shared_preload_libraries')"
        ).fetchone()
        audit_log = connection.execute(
            "SELECT current_setting('pgaudit.log')"
        ).fetchone()

    assert extension is not None
    assert preload is not None and "pgaudit" in preload[0].split(",")
    assert audit_log is not None and {"write", "ddl", "role"} <= set(audit_log[0].split(","))


def test_real_postgres_connector_executes_read_only_query():
    dsn = _dsn()
    target = "postgresql://127.0.0.1:55433/orqestra_test"
    with psycopg.connect(dsn) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS orqestra_live_revenue "
            "(id integer PRIMARY KEY, amount integer NOT NULL)"
        )
        connection.execute(
            "INSERT INTO orqestra_live_revenue (id, amount) VALUES (1, 42) "
            "ON CONFLICT (id) DO UPDATE SET amount = EXCLUDED.amount"
        )
        connection.commit()

    principal = Principal("live-user", "org-1", frozenset({"viewer"}))
    request = ExecutionRequest(
        principal,
        "analytics",
        "SELECT amount FROM orqestra_live_revenue ORDER BY id",
        max_rows=10,
    )
    bound = BoundExecutionRequest(
        request,
        ConnectorBinding(
            ConnectorIdentity("org-1", "analytics", "postgres"),
            target,
            SecretReference("connectors/org-1/analytics"),
            EgressPolicy(frozenset({target})),
        ),
    )

    result = asyncio.run(
        AsyncPostgresConnector(
            statement_timeout_seconds=5,
            secret_resolver=_TestSecretResolver(),
        ).execute(
            bound, CancellationToken()
        )
    )

    assert result == ({"amount": 42},)


def test_real_postgres_connector_rejects_mutation():
    _dsn()
    target = "postgresql://127.0.0.1:55433/orqestra_test"
    principal = Principal("live-user", "org-1", frozenset({"viewer"}))
    request = ExecutionRequest(
        principal,
        "analytics",
        "DELETE FROM orqestra_live_revenue",
    )
    bound = BoundExecutionRequest(
        request,
        ConnectorBinding(
            ConnectorIdentity("org-1", "analytics", "postgres"),
            target,
            SecretReference("connectors/org-1/analytics"),
            EgressPolicy(frozenset({target})),
        ),
    )

    with pytest.raises(ValueError):
        asyncio.run(
            AsyncPostgresConnector(statement_timeout_seconds=5).execute(
                bound, CancellationToken()
            )
        )


def test_provisioned_readonly_role_fails_closed_for_tenant_access():
    """Acceptance check for the deployment-provisioned, least-privilege role."""
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    source_id = f"role-acceptance-{os.getpid()}-{datetime.now(timezone.utc).timestamp()}"
    with psycopg.connect(dsn) as connection:
        connection.execute(
            """
            INSERT INTO catalog_sources
                (org_id, source_id, metadata_json, classification, created_at, updated_at)
            VALUES ('org-1', %s, '{}'::jsonb, 0, now(), now())
            """,
            (source_id,),
        )
        # This role must already have been provisioned by the deployment script.
        connection.execute("SET LOCAL ROLE orqestra_tenant_readonly")
        connection.execute("RESET app.org_id")
        assert connection.execute(
            "SELECT count(*) FROM catalog_sources WHERE source_id = %s",
            (source_id,),
        ).fetchone()[0] == 0

        connection.execute("SELECT set_config('app.org_id', 'org-1', true)")
        assert connection.execute(
            "SELECT count(*) FROM catalog_sources WHERE source_id = %s",
            (source_id,),
        ).fetchone()[0] == 1
        connection.execute("SELECT set_config('app.org_id', 'org-2', true)")
        assert connection.execute(
            "SELECT count(*) FROM catalog_sources WHERE source_id = %s",
            (source_id,),
        ).fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with connection.transaction():
                connection.execute(
                    """
                    INSERT INTO catalog_sources
                        (org_id, source_id, metadata_json, classification, created_at, updated_at)
                    VALUES ('org-1', %s, '{}'::jsonb, 0, now(), now())
                    """,
                    (f"{source_id}-write",),
                )
        connection.execute("RESET ROLE")
        connection.execute("DELETE FROM catalog_sources WHERE source_id = %s", (source_id,))


def test_pgvector_tables_require_matching_tenant_context():
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    with psycopg.connect(dsn) as connection:
        connection.execute(
            """
            DO $$
            BEGIN
                CREATE ROLE orqestra_rls_test NOLOGIN;
            EXCEPTION
                WHEN duplicate_object THEN NULL;
            END
            $$;
            """
        )
        connection.execute(
            "GRANT SELECT, INSERT ON memory_records TO orqestra_rls_test"
        )
        connection.execute("SET ROLE orqestra_rls_test")
        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-1",),
        )
        connection.execute(
            "SELECT set_config('app.memory_scope_id', %s, true)",
            ("org-1",),
        )
        connection.execute(
            """
            INSERT INTO memory_records (
                memory_id, org_id, scope, scope_id, content, classification,
                retention_policy, provenance_source, provenance_source_id,
                provenance_recorded_by, provenance_reason, metadata_json,
                created_at
            ) VALUES (
                'rls-memory-1', 'org-1', 'tenant', 'org-1', 'tenant memory',
                'internal', 'standard', 'test', 'rls-memory-1', 'test',
                'RLS test', '{}'::jsonb, now()
            )
            ON CONFLICT (memory_id) DO NOTHING
            """
        )
        connection.commit()

        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-2",),
        )
        connection.execute(
            "SELECT set_config('app.memory_scope_id', %s, true)",
            ("org-2",),
        )
        assert connection.execute(
            "SELECT count(*) FROM memory_records WHERE memory_id = %s",
            ("rls-memory-1",),
        ).fetchone()[0] == 0

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(
                """
                INSERT INTO memory_records (
                    memory_id, org_id, scope, scope_id, content, classification,
                    retention_policy, provenance_source, provenance_source_id,
                    provenance_recorded_by, provenance_reason, metadata_json,
                    created_at
                ) VALUES (
                    'rls-memory-2', 'org-1', 'tenant', 'org-1', 'cross-tenant',
                    'internal', 'standard', 'test', 'rls-memory-2', 'test',
                    'RLS test', '{}'::jsonb, now()
                )
                """
            )


def test_control_plane_tables_require_matching_tenant_context():
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    with psycopg.connect(dsn) as connection:
        connection.execute(
            """
            DO $$
            BEGIN
                CREATE ROLE orqestra_control_rls_test NOLOGIN;
            EXCEPTION
                WHEN duplicate_object THEN NULL;
            END
            $$;
            """
        )
        connection.execute(
            "GRANT SELECT, INSERT ON control_tasks, governance_events, workflow_reports TO orqestra_control_rls_test"
        )
        connection.execute("SET ROLE orqestra_control_rls_test")
        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-control-1",),
        )
        connection.execute(
            """
            INSERT INTO control_tasks (
                task_id, org_id, owner_json, goal, steps_json, status, version,
                created_at, updated_at
            ) VALUES (
                'rls-control-task-1', 'org-control-1',
                '{"user_id":"user-1","org_id":"org-control-1","roles":[],"attributes":{}}',
                'RLS test', '[]', 'pending', 0, now(), now()
            )
            ON CONFLICT (task_id) DO NOTHING
            """
        )
        connection.commit()

        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-control-2",),
        )
        assert connection.execute(
            "SELECT count(*) FROM control_tasks WHERE task_id = %s",
            ("rls-control-task-1",),
        ).fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(
                """
                INSERT INTO control_tasks (
                    task_id, org_id, owner_json, goal, steps_json, status, version,
                    created_at, updated_at
                ) VALUES (
                    'rls-control-task-2', 'org-control-1',
                    '{"user_id":"user-1","org_id":"org-control-1","roles":[],"attributes":{}}',
                    'cross-tenant', '[]', 'pending', 0, now(), now()
                )
                """
            )

        connection.rollback()
        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-control-1",),
        )
        connection.execute(
            """
            INSERT INTO workflow_reports (org_id, trace_id, report_json)
            VALUES ('org-control-1', 'rls-report-1', '{}'::jsonb)
            ON CONFLICT (org_id, trace_id) DO NOTHING
            """
        )
        connection.commit()
        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-control-2",),
        )
        assert connection.execute(
            "SELECT count(*) FROM workflow_reports WHERE trace_id = %s",
            ("rls-report-1",),
        ).fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(
                """
                INSERT INTO workflow_reports (org_id, trace_id, report_json)
                VALUES ('org-control-1', 'rls-report-2', '{}'::jsonb)
                """
            )


def test_semantic_facts_require_matching_tenant_context():
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    with psycopg.connect(dsn) as connection:
        connection.execute(
            """
            DO $$
            BEGIN
                CREATE ROLE orqestra_semantic_rls_test NOLOGIN;
            EXCEPTION
                WHEN duplicate_object THEN NULL;
            END
            $$;
            """
        )
        connection.execute(
            "GRANT SELECT, INSERT ON semantic_facts TO orqestra_semantic_rls_test"
        )
        connection.execute("SET ROLE orqestra_semantic_rls_test")
        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-semantic-1",),
        )
        connection.execute(
            """
            INSERT INTO semantic_facts (
                org_id, fact_type, fact_id, classification, fact_json,
                created_at, updated_at
            ) VALUES (
                'org-semantic-1', 'entity', 'rls-semantic-fact-1', 0,
                '{"tenant_id":"org-semantic-1"}'::jsonb, now(), now()
            )
            ON CONFLICT (org_id, fact_type, fact_id) DO NOTHING
            """
        )
        connection.commit()

        connection.execute("RESET app.org_id")
        assert connection.execute(
            "SELECT count(*) FROM semantic_facts WHERE fact_id = %s",
            ("rls-semantic-fact-1",),
        ).fetchone()[0] == 0

        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-semantic-1",),
        )
        assert connection.execute(
            "SELECT count(*) FROM semantic_facts WHERE fact_id = %s",
            ("rls-semantic-fact-1",),
        ).fetchone()[0] == 1

        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-semantic-2",),
        )
        assert connection.execute(
            "SELECT count(*) FROM semantic_facts WHERE fact_id = %s",
            ("rls-semantic-fact-1",),
        ).fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with connection.transaction():
                connection.execute(
                    """
                    INSERT INTO semantic_facts (
                        org_id, fact_type, fact_id, classification, fact_json,
                        created_at, updated_at
                    ) VALUES (
                        'org-semantic-1', 'entity', 'rls-semantic-fact-2', 0,
                        '{"tenant_id":"org-semantic-1"}'::jsonb, now(), now()
                    )
                    """
                )
        connection.execute("RESET ROLE")
        connection.execute(
            "DELETE FROM semantic_facts WHERE fact_id LIKE 'rls-semantic-fact-%'"
        )


def test_governance_events_are_append_only_at_database_boundary():
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    with psycopg.connect(dsn) as connection:
        connection.execute(
            """
            DO $$
            BEGIN
                CREATE ROLE orqestra_audit_append_test NOLOGIN;
            EXCEPTION
                WHEN duplicate_object THEN NULL;
            END
            $$;
            """
        )
        connection.execute(
            """
            GRANT SELECT, INSERT, UPDATE, DELETE
            ON governance_events TO orqestra_audit_append_test
            """
        )
        connection.execute(
            """
            GRANT USAGE, SELECT
            ON SEQUENCE governance_events_sequence_seq
            TO orqestra_audit_append_test
            """
        )
        connection.execute("SET ROLE orqestra_audit_append_test")
        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-audit-append",),
        )
        connection.execute(
            """
            INSERT INTO governance_events (
                event_id, org_id, event_type, actor_user_id, decision, reason,
                payload_json, occurred_at, prev_audit_hash, audit_hash
            ) VALUES (
                'audit-append-only-1', 'org-audit-append', 'test.event',
                'audit-user', 'allow', 'test', '{}'::jsonb, now(), '', 'hash-1'
            )
            ON CONFLICT (event_id) DO NOTHING
            """
        )
        connection.commit()

        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-audit-append",),
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
            connection.execute(
                """
                UPDATE governance_events
                SET reason = 'tampered'
                WHERE event_id = 'audit-append-only-1'
                """
            )
        connection.rollback()
        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-audit-append",),
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
            connection.execute(
                """
                DELETE FROM governance_events
                WHERE event_id = 'audit-append-only-1'
                """
            )

        connection.rollback()
        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-audit-append-other",),
        )
        assert connection.execute(
            "SELECT count(*) FROM governance_events WHERE event_id = %s",
            ("audit-append-only-1",),
        ).fetchone()[0] == 0
        connection.execute("RESET ROLE")


def test_temporal_step_results_require_matching_tenant_context():
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    with psycopg.connect(dsn) as connection:
        connection.execute(
            """
            DO $$
            BEGIN
                CREATE ROLE orqestra_step_results_rls_test NOLOGIN;
            EXCEPTION
                WHEN duplicate_object THEN NULL;
            END
            $$;
            """
        )
        connection.execute(
            """
            GRANT SELECT, INSERT, UPDATE, DELETE
            ON temporal_step_results
            TO orqestra_step_results_rls_test
            """
        )
        connection.execute("SET ROLE orqestra_step_results_rls_test")
        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-step-1",),
        )
        connection.execute(
            """
            INSERT INTO temporal_step_results
                (org_id, key, request_hash, response_json, created_at)
            VALUES ('org-step-1', 'rls-key-1', 'hash-1', '{}'::jsonb, now())
            """
        )
        connection.commit()

        connection.execute(
            "SELECT set_config('app.org_id', %s, true)",
            ("org-step-2",),
        )
        assert connection.execute(
            "SELECT count(*) FROM temporal_step_results WHERE key = %s",
            ("rls-key-1",),
        ).fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(
                """
                INSERT INTO temporal_step_results
                    (org_id, key, request_hash, response_json, created_at)
                VALUES ('org-step-1', 'rls-key-2', 'hash-2', '{}'::jsonb, now())
                """
            )


def test_temporal_step_results_fail_closed_without_tenant_context():
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    with psycopg.connect(dsn) as connection:
        connection.execute(
            """
            DO $$
            BEGIN
                CREATE ROLE orqestra_step_results_missing_ctx_test NOLOGIN;
            EXCEPTION
                WHEN duplicate_object THEN NULL;
            END
            $$;
            """
        )
        connection.execute(
            """
            GRANT SELECT, INSERT
            ON temporal_step_results
            TO orqestra_step_results_missing_ctx_test
            """
        )
        connection.execute("SET ROLE orqestra_step_results_missing_ctx_test")
        connection.execute("RESET app.org_id")

        assert connection.execute(
            "SELECT count(*) FROM temporal_step_results"
        ).fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(
                """
                INSERT INTO temporal_step_results
                    (org_id, key, request_hash, response_json, created_at)
                VALUES ('org-missing-context', 'k1', 'hash-1', '{}'::jsonb, now())
                """
            )


def test_temporal_step_result_keys_are_tenant_scoped():
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    with psycopg.connect(dsn) as connection:
        connection.execute(
            """
            DO $$
            BEGIN
                CREATE ROLE orqestra_step_results_key_test NOLOGIN;
            EXCEPTION
                WHEN duplicate_object THEN NULL;
            END
            $$;
            """
        )
        connection.execute(
            """
            GRANT SELECT, INSERT
            ON temporal_step_results
            TO orqestra_step_results_key_test
            """
        )
        connection.execute("SET ROLE orqestra_step_results_key_test")
        for org_id in ("org-step-key-1", "org-step-key-2"):
            connection.execute(
                "SELECT set_config('app.org_id', %s, true)",
                (org_id,),
            )
            connection.execute(
                """
                INSERT INTO temporal_step_results
                    (org_id, key, request_hash, response_json, created_at)
                VALUES (%s, 'shared-key', 'hash', '{}'::jsonb, now())
                """,
                (org_id,),
            )
        connection.commit()




def test_postgres_memory_store_persists_and_retrieves_vectors():
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)

    class Provider:
        model = "test-embedding"
        dimensions = 1536

        def embed(self, text: str) -> tuple[float, ...]:
            vector = [0.0] * self.dimensions
            vector[0 if "first" in text else 1] = 1.0
            return tuple(vector)

    principal = Principal("memory-user", "org-memory")
    other_principal = Principal("other-user", "org-other")
    record = MemoryRecord(
        org_id="org-memory",
        scope=MemoryScope.TENANT,
        scope_id="org-memory",
        content="first durable memory",
        classification=MemoryClassification.INTERNAL,
        retention=MemoryRetention(RetentionClass.STANDARD),
        provenance=MemoryProvenance("test", "memory-1", "test", "integration"),
        metadata={"source": "integration"},
        memory_id="postgres-memory-1",
        created_at=datetime.now(timezone.utc),
    )
    store = PostgresMemoryStore(dsn, embedding_provider=Provider())

    store.write(principal, record)

    assert store.get(principal, record.memory_id, scope_id="org-memory") == record
    with psycopg.connect(dsn) as connection:
        assert connection.execute(
            """
            SELECT count(*) FROM embedding_jobs
            WHERE org_id = %s AND object_type = 'memory' AND object_id = %s
            """,
            (principal.org_id, record.memory_id),
        ).fetchone()[0] == 0

    pending_record = replace(
        record,
        memory_id="postgres-memory-pending",
        content="pending durable memory",
    )
    PostgresMemoryStore(dsn).write(principal, pending_record)
    with psycopg.connect(dsn) as connection:
        assert connection.execute(
            """
            SELECT status FROM embedding_jobs
            WHERE org_id = %s AND object_type = 'memory' AND object_id = %s
            """,
            (principal.org_id, pending_record.memory_id),
        ).fetchone()[0] == "pending"
    with pytest.raises(MemoryNotFound):
        store.get(other_principal, record.memory_id, scope_id="org-memory")
    similar = store.retrieve_similar(
        principal,
        [1.0] + [0.0] * 1535,
        scope_id="org-memory",
    )
    assert similar == (record,)


def test_postgres_memory_lifecycle_is_tenant_scoped():
    dsn = _dsn()
    store = PostgresMemoryStore(dsn)
    principal = Principal("lifecycle-user", "org-lifecycle")
    other_principal = Principal("other-user", "org-lifecycle-other")
    now = datetime.now(timezone.utc)

    def make(memory_id: str, org_id: str, *, expires_at: datetime | None = None):
        retention = (
            MemoryRetention(RetentionClass.EPHEMERAL, expires_at=expires_at)
            if expires_at is not None
            else MemoryRetention(RetentionClass.STANDARD)
        )
        return MemoryRecord(
            org_id=org_id,
            scope=MemoryScope.TENANT,
            scope_id=org_id,
            content="lifecycle memory",
            classification=MemoryClassification.INTERNAL,
            retention=retention,
            provenance=MemoryProvenance("test", memory_id, "test", "integration"),
            memory_id=memory_id,
            created_at=now,
        )

    past = now - timedelta(days=1)
    store.write(
        principal,
        make("lifecycle-expired", "org-lifecycle", expires_at=past),
    )
    active = make("lifecycle-active", "org-lifecycle")
    store.write(principal, active)
    store.write(
        other_principal,
        make("lifecycle-other-expired", "org-lifecycle-other", expires_at=past),
    )

    assert store.purge_expired(other_principal, scope_id="org-lifecycle") == 0
    with pytest.raises(MemoryNotFound):
        store.delete(other_principal, "lifecycle-active", scope_id="org-lifecycle")

    assert store.purge_expired(principal, scope_id="org-lifecycle") == 1
    assert (
        store.get(principal, "lifecycle-active", scope_id="org-lifecycle") == active
    )
    assert store.purge_expired(principal, scope_id="org-lifecycle") == 0

    store.delete(principal, "lifecycle-active", scope_id="org-lifecycle")
    with pytest.raises(MemoryNotFound):
        store.get(principal, "lifecycle-active", scope_id="org-lifecycle")
    with pytest.raises(MemoryNotFound):
        store.delete(principal, "lifecycle-active", scope_id="org-lifecycle")

    assert (
        store.purge_expired(other_principal, scope_id="org-lifecycle-other") == 1
    )


def test_postgres_catalog_and_embedding_index_are_tenant_scoped():
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    principal = Principal("catalog-user", "org-catalog")
    other_principal = Principal("other-user", "org-other")
    source = DataSourceMetadata(
        tenant_id="org-catalog",
        source_id="warehouse",
        name="Warehouse",
        kind=SourceKind.WAREHOUSE,
        classification=Classification.PUBLIC,
    )
    catalog = PostgresSemanticCatalog(dsn)
    catalog.upsert(principal, source)

    assert catalog.read(principal) == (source,)
    assert catalog.read(other_principal) == ()
    with psycopg.connect(dsn) as connection:
        assert connection.execute(
            """
            SELECT status FROM embedding_jobs
            WHERE org_id = %s AND object_type = 'catalog_source'
              AND object_id = %s
            """,
            (principal.org_id, source.source_id),
        ).fetchone()[0] == "pending"

    class Provider:
        model = "test-embedding"
        dimensions = 1536

        def embed(self, text: str) -> tuple[float, ...]:
            vector = [0.0] * self.dimensions
            vector[0 if "warehouse" in text else 1] = 1.0
            return tuple(vector)

    index = PostgresCatalogEmbeddingIndex(dsn, Provider())
    index.index(principal, "warehouse", "warehouse customer metadata", Classification.PUBLIC)

    assert index.search(principal, "warehouse", limit=1) == (
        ("warehouse", 1.0, "warehouse customer metadata"),
    )
    assert index.search(other_principal, "warehouse") == ()


def test_every_application_table_enforces_forced_row_level_security():
    """Guard the tenant-isolation inventory against new unprotected tables."""

    # Throwaway table created by the connector test above; it carries no
    # tenant-owned state and is never part of the deployed schema.
    non_application_tables = frozenset({"orqestra_live_revenue"})
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    with psycopg.connect(dsn) as connection:
        rows = connection.execute(
            """
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                   (SELECT count(*) FROM pg_policies p
                    WHERE p.schemaname = 'public' AND p.tablename = c.relname)
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r'
            ORDER BY c.relname
            """
        ).fetchall()

    assert rows
    offenders = [
        (name, enabled, forced, policies)
        for name, enabled, forced, policies in rows
        if name not in non_application_tables
        and (not enabled or not forced or policies == 0)
    ]
    assert offenders == []


def test_directory_users_are_tenant_scoped_and_versioned():
    dsn = _dsn()
    store = PostgresControlPlaneStore(dsn)
    created = store.upsert_directory_user(
        "org-dir-1", user_id="user-1", user_name="ada", active=True
    )
    assert created.version == 1

    updated = store.upsert_directory_user(
        "org-dir-1", user_id="user-1", user_name="ada lovelace", active=False
    )
    assert updated.version == 2
    assert updated.active is False

    assert store.get_directory_user("org-dir-2", "user-1") is None
    users, total = store.list_directory_users(
        "org-dir-1", user_name="ada lovelace"
    )
    assert total == 1
    assert users[0].user_id == "user-1"

    with pytest.raises(DirectoryConflict):
        store.upsert_directory_user(
            "org-dir-1", user_id="user-2", user_name="ada lovelace", active=True
        )


def test_workflow_schedules_are_tenant_scoped_and_versioned():
    from datetime import datetime, timezone

    from read_workflows import ReadPlanStep

    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    repository = PostgresScheduleRepository(dsn)
    now = datetime.now(timezone.utc)
    schedule = WorkflowSchedule(
        schedule_id="live-schedule-1",
        org_id="org-sched-1",
        owner_user_id="user-1",
        owner_roles=frozenset({"admin"}),
        kind=ScheduleKind.GOVERNED_READ,
        goal="monthly revenue",
        steps=(ReadPlanStep("read", "data.plan_read_query", {"goal": "revenue"}),),
        cron="*/5 * * * *",
        time_zone="UTC",
        enabled=True,
        version=1,
        created_at=now,
        updated_at=now,
    )
    repository.create(schedule)
    try:
        assert repository.get("org-sched-2", "live-schedule-1") is None
        stored = repository.get("org-sched-1", "live-schedule-1")
        assert stored == schedule
        assert repository.count("org-sched-1") == 1
        disabled = repository.set_enabled(
            "org-sched-1", "live-schedule-1", False, expected_version=1
        )
        assert disabled.enabled is False
        assert disabled.version == 2
        assert repository.list("org-sched-1")[0].schedule_id == "live-schedule-1"
    finally:
        repository.delete("org-sched-1", "live-schedule-1")
    assert repository.get("org-sched-1", "live-schedule-1") is None


def _inventory_tables() -> set[str]:
    text = Path("docs/tenant-isolation-inventory.md").read_text(encoding="utf-8")
    return set(re.findall(r"^\| `([a-z_]+)` \|", text, flags=re.MULTILINE))


def test_tenant_isolation_inventory_matches_the_deployed_schema():
    """Every deployed application table is recorded in the inventory doc."""
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    non_application_tables = frozenset({"orqestra_live_revenue"})
    with psycopg.connect(dsn) as connection:
        deployed = {
            row[0]
            for row in connection.execute(
                """
                SELECT c.relname
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'r'
                """
            )
        }
    assert deployed - non_application_tables == _inventory_tables()


def test_provisioned_roles_cover_every_inventory_table():
    """The deployment role script grants least privilege for every tenant table."""
    dsn = _dsn()
    PostgresControlPlaneStore(dsn)
    with psycopg.connect(dsn) as connection:
        grants = connection.execute(
            """
            SELECT table_name, grantee, privilege_type
            FROM information_schema.role_table_grants
            WHERE table_schema = 'public'
              AND grantee IN
                  ('orqestra_control_runtime', 'orqestra_tenant_readonly')
            """
        ).fetchall()
    by_role: dict[str, dict[str, set[str]]] = {}
    for table, grantee, privilege in grants:
        by_role.setdefault(grantee, {}).setdefault(table, set()).add(privilege)
    runtime = by_role.get("orqestra_control_runtime", {})
    for table in _inventory_tables():
        assert runtime.get(table), f"{table} has no control-runtime grant"
    readonly = {
        table: privileges
        for table, privileges in by_role.get("orqestra_tenant_readonly", {}).items()
        if table != "orqestra_live_revenue"
    }
    assert set(readonly) == {
        "memory_records",
        "catalog_sources",
        "semantic_facts",
        "catalog_embeddings",
    }
    assert all(privileges == {"SELECT"} for privileges in readonly.values())
