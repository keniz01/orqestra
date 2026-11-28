#!/usr/bin/env bash
set -euo pipefail

compose=(docker compose -f docker-compose.test.yml)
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
"${compose[@]}" exec -T postgres psql -U orqestra_test -d orqestra_test \
  -v ON_ERROR_STOP=1 \
  -c "CREATE TABLE IF NOT EXISTS recovery_marker (id integer PRIMARY KEY, value text NOT NULL);" \
  -c "INSERT INTO recovery_marker (id, value) VALUES (1, 'before-restart') ON CONFLICT (id) DO UPDATE SET value = EXCLUDED.value;"
"${compose[@]}" restart postgres >/dev/null
"${compose[@]}" up --detach --wait postgres >/dev/null

marker="$("${compose[@]}" exec -T postgres psql -U orqestra_test -d orqestra_test -At \
  -c "SELECT value FROM recovery_marker WHERE id = 1;")"
test "$marker" = "before-restart"

"${compose[@]}" exec -T postgres pg_dump -U orqestra_test -d orqestra_test >"$dump_file"
"${compose[@]}" exec -T postgres psql -U orqestra_test -d orqestra_test \
  -v ON_ERROR_STOP=1 \
  -c "DROP TABLE recovery_marker;"
"${compose[@]}" exec -T postgres psql -U orqestra_test -d orqestra_test \
  -v ON_ERROR_STOP=1 <"$dump_file" >/dev/null

restored="$("${compose[@]}" exec -T postgres psql -U orqestra_test -d orqestra_test -At \
  -c "SELECT value FROM recovery_marker WHERE id = 1;")"
test "$restored" = "before-restart"

export ORQESTRA_TEST_POSTGRES_DSN="postgresql://orqestra_test:orqestra_test_password@127.0.0.1:55433/orqestra_test"
python3 -m pytest -q \
  tests/integration/test_live_postgres.py \
  packages/governed_orchestrator/tests/test_postgres_store.py \
  packages/read_workflows/tests/test_read_workflows.py \
  packages/workflow_reliability/tests/test_reliability.py

printf 'staging recovery validation passed for immutable tag %s\n' "$tag"
