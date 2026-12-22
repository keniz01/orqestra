#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

: "${WEB01_ENV_FILE:=$repo_root/.web01/web01.env}"
[[ -r "$WEB01_ENV_FILE" ]] || {
  printf 'Missing web01 environment file: %s\n' "$WEB01_ENV_FILE" >&2
  exit 1
}
while IFS= read -r line; do
  if [[ "$line" =~ ^([A-Z][A-Z0-9_]*)=(.*)$ ]]; then
    name="${BASH_REMATCH[1]}"
    if [[ -z "${!name+x}" ]]; then
      export "$name=${BASH_REMATCH[2]}"
    fi
  fi
done <"$WEB01_ENV_FILE"

: "${WEB01_OPENBAO_SECRET_PATH:?Set WEB01_OPENBAO_SECRET_PATH}"
: "${WEB01_OPENBAO_TOKEN_FILE:?Set WEB01_OPENBAO_TOKEN_FILE}"
: "${WEB01_OPENBAO_CONFIG_DIR:?Set WEB01_OPENBAO_CONFIG_DIR}"
: "${WEB01_SECRET_DIR:?Set WEB01_SECRET_DIR}"
: "${WEB01_COMPOSE_PROJECT:=orqestra-web01}"

[[ -r "$WEB01_OPENBAO_TOKEN_FILE" ]] || {
  printf 'OpenBao token file is not readable.\n' >&2
  exit 1
}
mkdir -m 700 -p "$WEB01_SECRET_DIR"

compose=(
  docker compose
  --project-name "$WEB01_COMPOSE_PROJECT"
  --env-file "$WEB01_ENV_FILE"
  -f docker-compose.yml
  -f docker-compose.keycloak.yml
  -f docker-compose.wave2-temporal.yml
  -f docker-compose.wave2-temporal-mtls.yml
  -f docker-compose.wave2-presidio.yml
  -f docker-compose.wave2-openmetadata.yml
  -f docker-compose.wave2-worm.yml
  -f docker-compose.web01.yml
)
token="$(cat "$WEB01_OPENBAO_TOKEN_FILE")"
secret_json="$(
  "${compose[@]}" exec -T \
    -e BAO_ADDR=https://openbao:8200 \
    -e BAO_TOKEN="$token" \
    -e BAO_CACERT=/openbao/tls/ca.crt \
    openbao bao kv get -format=json "$WEB01_OPENBAO_SECRET_PATH"
)"

SECRET_JSON="$secret_json" WEB01_SECRET_DIR="$WEB01_SECRET_DIR" python3 - <<'PY'
import json
import os
from pathlib import Path

payload = json.loads(os.environ["SECRET_JSON"])
values = payload["data"]["data"]
target = Path(os.environ["WEB01_SECRET_DIR"])
files = {
    "postgres_password": "postgres-password",
    "redis_password": "redis-password",
    "oidc_issuer": "oidc-issuer",
    "oidc_client_id": "oidc-client-id",
    "oidc_client_secret": "oidc-client-secret",
    "tenant_databases": "tenant-databases.json",
    "control_database_dsn": "control-database-dsn",
    "model_api_key": "model-api-key",
    "embedding_api_key": "embedding-api-key",
    "temporal_db_password": "temporal-db-password",
    "keycloak_admin_password": "keycloak-admin-password",
}
for key, filename in files.items():
    if key not in values:
        raise SystemExit(f"OpenBao secret is missing required field: {key}")
    path = target / filename
    value = values[key]
    if key == "tenant_databases":
        value = json.dumps(value, separators=(",", ":"))
    path.write_text(str(value).rstrip() + "\n", encoding="utf-8")
    path.chmod(0o600)
PY

printf 'web01 runtime secret files refreshed from OpenBao at %s\n' \
  "$WEB01_OPENBAO_SECRET_PATH"
