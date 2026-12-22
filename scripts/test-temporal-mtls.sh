#!/usr/bin/env bash
# Run the live Temporal mutual-TLS tests through the nginx gRPC proxy.
#
# The proxy is the mTLS boundary: native frontend client-auth is not viable
# with the auto-setup image because its internal clients cannot present
# client certificates.
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_root"

state_dir="${ORQESTRA_TEMPORAL_TLS_STATE_DIR:-$project_root/.local/temporal-tls}"
if [[ ! -s "$state_dir/ca.crt" || ! -s "$state_dir/ca.key" ||
  ! -s "$state_dir/client.crt" || ! -s "$state_dir/client.key" ]]; then
  ./scripts/setup-local-temporal-tls.sh
fi

docker compose -p orqestra \
  -f docker-compose.yml \
  -f docker-compose.wave2-temporal.yml \
  -f docker-compose.wave2-temporal-mtls.yml \
  up -d --no-deps temporal-mtls-proxy

python_bin="${PYTHON:-}"
if [[ -z "$python_bin" ]]; then
  if [[ -x "$project_root/.venv/bin/python" ]]; then
    python_bin="$project_root/.venv/bin/python"
  else
    python_bin=python3
  fi
fi

ORQESTRA_TEST_TEMPORAL_MTLS_ADDRESS="${ORQESTRA_TEST_TEMPORAL_MTLS_ADDRESS:-localhost:7234}" \
ORQESTRA_TEST_TEMPORAL_MTLS_CA_FILE="$state_dir/ca.crt" \
ORQESTRA_TEST_TEMPORAL_MTLS_CA_KEY_FILE="$state_dir/ca.key" \
ORQESTRA_TEST_TEMPORAL_MTLS_CLIENT_CERT_FILE="$state_dir/client.crt" \
ORQESTRA_TEST_TEMPORAL_MTLS_CLIENT_KEY_FILE="$state_dir/client.key" \
  "$python_bin" -m pytest tests/integration/test_temporal_mtls_live.py "$@"
