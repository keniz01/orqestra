#!/usr/bin/env bash
set -euo pipefail

compose=(docker compose -p orqestra-test -f docker-compose.test.yml)
tag="${ORQESTRA_IMAGE_TAG:-recovery-${GITHUB_SHA:-local}}"
dump_file="$(mktemp -t orqestra-recovery.XXXXXX.sql)"
cleanup() {
  rm -f "$dump_file"
  "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT

./scripts/validate-compose.sh
docker build --file Dockerfile.control --tag "orqestra-control:${tag}" .
docker build --file Dockerfile.web --tag "orqestra-web:${tag}" .

"${compose[@]}" up --detach --wait postgres
# The live suite below asserts the deployed schema, so apply the same
# migrations and deployment-owned roles as the live-postgres harness.
for migration in migrations/*.sql; do
  "${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 \
    -U orqestra_test -d orqestra_test <"$migration" >/dev/null
done
"${compose[@]}" exec -T postgres psql -v ON_ERROR_STOP=1 \
  -U orqestra_test -d orqestra_test <scripts/provision-postgres-roles.sql >/dev/null
"${compose[@]}" exec -T postgres psql -U orqestra_test -d orqestra_test \
  -v ON_ERROR_STOP=1 \
  -c "CREATE TABLE IF NOT EXISTS recovery_marker (id integer PRIMARY KEY, value text NOT NULL);" \
  -c "INSERT INTO recovery_marker (id, value) VALUES (1, 'before-restart') ON CONFLICT (id) DO UPDATE SET value = EXCLUDED.value;"
"${compose[@]}" restart postgres >/dev/null
"${compose[@]}" up --detach --wait postgres >/dev/null

marker="$("${compose[@]}" exec -T postgres psql -U orqestra_test -d orqestra_test -At \
  -c "SELECT value FROM recovery_marker WHERE id = 1;")"
test "$marker" = "before-restart"

"${compose[@]}" exec -T postgres pg_dump \
  -U orqestra_test -d orqestra_test >"$dump_file"
# Restore into a separate database: restoring over the source would re-run
# ALTER DEFAULT PRIVILEGES and leave the live suite's schema invariants dirty.
restore_db="orqestra_test_restore"
"${compose[@]}" exec -T postgres psql -U orqestra_test -d orqestra_test \
  -v ON_ERROR_STOP=1 \
  -c "DROP DATABASE IF EXISTS $restore_db;" \
  -c "CREATE DATABASE $restore_db;"
"${compose[@]}" exec -T postgres psql -U orqestra_test -d "$restore_db" \
  -v ON_ERROR_STOP=1 <"$dump_file" >/dev/null

restored="$("${compose[@]}" exec -T postgres psql -U orqestra_test -d "$restore_db" -At \
  -c "SELECT value FROM recovery_marker WHERE id = 1;")"
test "$restored" = "before-restart"
"${compose[@]}" exec -T postgres psql -U orqestra_test -d orqestra_test \
  -v ON_ERROR_STOP=1 -c "DROP TABLE recovery_marker;" >/dev/null
"${compose[@]}" exec -T postgres psql -U orqestra_test -d orqestra_test \
  -v ON_ERROR_STOP=1 -c "DROP DATABASE $restore_db;" >/dev/null

export ORQESTRA_TEST_POSTGRES_DSN="postgresql://orqestra_test:orqestra_test_password@127.0.0.1:55433/orqestra_test"
python_cmd=(python3)
if ! "${python_cmd[@]}" -c 'import pytest' >/dev/null 2>&1 && [[ -x .venv/bin/python ]]; then
  python_cmd=(.venv/bin/python)
fi
"${python_cmd[@]}" -m pytest -q \
  tests/integration/test_live_postgres.py \
  packages/governed_orchestrator/tests/test_postgres_store.py \
  packages/read_workflows/tests/test_read_workflows.py \

printf 'staging recovery validation passed for immutable tag %s\n' "$tag"
