#!/usr/bin/env bash
set -euo pipefail

compose=(docker compose -f docker-compose.test.yml)
cleanup() {
  "${compose[@]}" down --volumes --remove-orphans
}
trap cleanup EXIT

"${compose[@]}" up --detach --wait postgres
# This ephemeral local harness applies the same migration and deployment-owned
# role script used by operators; application startup never provisions roles.
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < migrations/001_control_plane.sql
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < migrations/002_drop_legacy_workflow_engine.sql
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 -U orqestra_test -d orqestra_test < scripts/provision-postgres-roles.sql
export ORQESTRA_TEST_POSTGRES_DSN="postgresql://orqestra_test:orqestra_test_password@127.0.0.1:55433/orqestra_test"
if [[ -x .venv/bin/pytest ]]; then
  pytest_bin="./.venv/bin/pytest"
else
  pytest_bin="pytest"
fi
"$pytest_bin" -q tests/integration/test_live_postgres.py packages/governed_orchestrator/tests/test_postgres_store.py
