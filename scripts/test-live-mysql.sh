#!/usr/bin/env bash
# Live MySQL connector acceptance against the Docker test harness.
set -euo pipefail

compose=(docker compose -p orqestra-test -f docker-compose.test.yml)
cleanup() {
  "${compose[@]}" down --volumes --remove-orphans
}
trap cleanup EXIT

"${compose[@]}" up --detach --wait mysql
export ORQESTRA_TEST_MYSQL_TARGET="mysql://127.0.0.1:53306/warehouse_a"
if [[ -x .venv/bin/pytest ]]; then
  pytest_bin="./.venv/bin/pytest"
else
  pytest_bin="pytest"
fi
"$pytest_bin" -q tests/integration/test_live_mysql.py
