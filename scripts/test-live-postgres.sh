#!/usr/bin/env bash
set -euo pipefail

compose=(docker compose -p orqestra-test -f docker-compose.test.yml)
cleanup() {
  "${compose[@]}" down --volumes --remove-orphans
}
trap cleanup EXIT

"${compose[@]}" up --detach --wait postgres
# This ephemeral local harness applies the same migration and deployment-owned
# role script used by operators; application startup never provisions roles.
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < migrations/001_control_plane.sql
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < migrations/002_drop_legacy_workflow_engine.sql
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < migrations/003_approvals.sql
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < migrations/004_approval_inbox.sql
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < migrations/005_agent_identities.sql
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < migrations/006_directory.sql
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < migrations/007_workflow_schedules.sql
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < migrations/008_directory_groups.sql
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < migrations/009_tenant_database_bindings.sql
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < scripts/provision-postgres-roles.sql
export ORQESTRA_TEST_POSTGRES_DSN="postgresql://orqestra_test:orqestra_test_password@127.0.0.1:55433/orqestra_test"
if [[ -x .venv/bin/pytest ]]; then
  pytest_bin="./.venv/bin/pytest"
else
  pytest_bin="pytest"
fi
"$pytest_bin" -q \
  tests/integration/test_live_postgres.py \
  tests/integration/test_governance_contracts.py \
  tests/integration/test_fixture_tenant.py \
  tests/integration/test_embedding_worker_live.py \
  tests/integration/test_phase3_exit.py \
  tests/integration/test_phase4_exit.py \
  packages/governed_orchestrator/tests/test_postgres_store.py \
  packages/governed_orchestrator/tests/test_report_store.py \
  packages/approval_plane/tests/test_approval_store.py \
  packages/governance/tests/test_ledger.py \
  packages/memory_service/tests/test_memory_service.py \
  packages/memory_service/tests/test_lifecycle.py \
  packages/task_runtime/tests/test_task_store.py \
  packages/semantic_catalog/tests/test_repository.py \
  packages/semantic_catalog/tests/test_semantic_facts.py \
  packages/semantic_catalog/tests/test_catalog.py \
  packages/semantic_catalog/tests/test_quality_retrieval.py
