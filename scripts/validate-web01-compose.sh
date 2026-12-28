#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"
tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT

for name in postgres redis oidc_issuer oidc_client_id oidc_client_secret \
  tenant_databases control_database_dsn model_api_key embedding_api_key \
  temporal_db_password keycloak_admin_password; do
  printf 'validation\n' >"$tmp_dir/$name"
done
mkdir -p "$tmp_dir/openbao-config" "$tmp_dir/openbao-tls"
cp deploy/web01/openbao-config.hcl "$tmp_dir/openbao-config/config.hcl"
touch "$tmp_dir/openbao-tls/server.crt" "$tmp_dir/openbao-tls/server.key" \
  "$tmp_dir/openbao-tls/ca.crt"

export POSTGRES_PASSWORD_FILE="$tmp_dir/postgres"
export REDIS_PASSWORD_FILE="$tmp_dir/redis"
export ORQESTRA_OIDC_ISSUER_FILE="$tmp_dir/oidc_issuer"
export ORQESTRA_OIDC_CLIENT_ID_FILE="$tmp_dir/oidc_client_id"
export ORQESTRA_OIDC_CLIENT_SECRET_FILE="$tmp_dir/oidc_client_secret"
export ORQESTRA_TENANT_DATABASES_FILE="$tmp_dir/tenant_databases"
export ORQESTRA_CONTROL_DATABASE_DSN_FILE="$tmp_dir/control_database_dsn"
export ORQESTRA_MODEL_API_KEY_FILE="$tmp_dir/model_api_key"
export ORQESTRA_EMBEDDING_API_KEY_FILE="$tmp_dir/embedding_api_key"
export TEMPORAL_DB_PASSWORD_FILE="$tmp_dir/temporal_db_password"
export TEMPORAL_DB_PASSWORD=validation-only
export ORQESTRA_KEYCLOAK_ADMIN_PASSWORD_FILE="$tmp_dir/keycloak_admin_password"
export OPENMETADATA_DB_USER=validation
export OPENMETADATA_DB_PASSWORD=validation-only
export OPENMETADATA_DB_HOST=postgres
export OPENMETADATA_PIPELINE_ENDPOINT=http://openmetadata:8585
export RUSTFS_ACCESS_KEY=validation
export RUSTFS_SECRET_KEY=validation-only
export ORQESTRA_APP_HOSTNAME=app.example.test
export ORQESTRA_ID_HOSTNAME=id.example.test
export ORQESTRA_CADDY_IMAGE=caddy:validation@sha256:0000000000000000000000000000000000000000000000000000000000000000
export ORQESTRA_OPENBAO_IMAGE=openbao/openbao:validation
export ORQESTRA_PROMETHEUS_IMAGE=prom/prometheus:validation
export ORQESTRA_GRAFANA_IMAGE=grafana/grafana:validation
export ORQESTRA_NODE_EXPORTER_IMAGE=prom/node-exporter:validation
export WEB01_OPENBAO_CONFIG_DIR="$tmp_dir/openbao-config"
export WEB01_OPENBAO_TLS_DIR="$tmp_dir/openbao-tls"
export WEB01_TEMPORAL_TLS_DIR="$tmp_dir/temporal-tls"
mkdir -p "$WEB01_TEMPORAL_TLS_DIR"
touch "$WEB01_TEMPORAL_TLS_DIR/ca.crt" "$WEB01_TEMPORAL_TLS_DIR/temporal.crt" \
  "$WEB01_TEMPORAL_TLS_DIR/temporal.key"

docker compose \
  -f docker-compose.yml \
  -f docker-compose.keycloak.yml \
  -f docker-compose.wave2-temporal.yml \
  -f docker-compose.wave2-temporal-mtls.yml \
  -f docker-compose.wave2-presidio.yml \
  -f docker-compose.wave2-openmetadata.yml \
  -f docker-compose.wave2-worm.yml \
  -f docker-compose.web01.yml \
  --profile temporal-worker config --quiet

docker compose \
  -f docker-compose.yml \
  -f docker-compose.staging.yml config --quiet

printf 'web01 Compose validation passed\n'
