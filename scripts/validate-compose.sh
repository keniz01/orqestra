#!/usr/bin/env bash
set -euo pipefail

tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT

printf 'ci-password\n' >"$tmp_dir/postgres-password"
printf 'ci-redis-password\n' >"$tmp_dir/redis-password"
printf 'https://id.example.test/realms/orqestra\n' >"$tmp_dir/oidc-issuer"
printf 'orqestra-api\n' >"$tmp_dir/oidc-audience"
printf 'https://id.example.test/realms/orqestra/protocol/openid-connect/certs\n' \
  >"$tmp_dir/oidc-jwks-url"
printf 'orqestra-client\n' >"$tmp_dir/oidc-client-id"
printf 'ci-client-secret\n' >"$tmp_dir/oidc-client-secret"
printf '{"org-1":{"analytics":"postgresql://postgres:5432/orqestra"}}\n' \
  >"$tmp_dir/tenant-databases.json"
printf 'postgresql://orqestra:ci-password@postgres:5432/orqestra\n' \
  >"$tmp_dir/control-database-dsn"
printf 'ci-temporal-password\n' >"$tmp_dir/temporal-db-password"
touch "$tmp_dir/model-api-key"
touch "$tmp_dir/embedding-api-key"

export POSTGRES_PASSWORD_FILE="$tmp_dir/postgres-password"
export REDIS_PASSWORD_FILE="$tmp_dir/redis-password"
export ORQESTRA_OIDC_ISSUER_FILE="$tmp_dir/oidc-issuer"
export ORQESTRA_OIDC_AUDIENCE_FILE="$tmp_dir/oidc-audience"
export ORQESTRA_OIDC_JWKS_URL_FILE="$tmp_dir/oidc-jwks-url"
export ORQESTRA_OIDC_CLIENT_ID_FILE="$tmp_dir/oidc-client-id"
export ORQESTRA_OIDC_CLIENT_SECRET_FILE="$tmp_dir/oidc-client-secret"
export ORQESTRA_OIDC_REDIRECT_URI="http://localhost:8080/auth/callback"
export ORQESTRA_ALLOWED_ORIGINS="http://localhost:8080"
export ORQESTRA_TENANT_DATABASES_FILE="$tmp_dir/tenant-databases.json"
export ORQESTRA_CONTROL_DATABASE_DSN_FILE="$tmp_dir/control-database-dsn"
export ORQESTRA_MODEL_API_KEY_FILE="$tmp_dir/model-api-key"
export ORQESTRA_EMBEDDING_API_KEY_FILE="$tmp_dir/embedding-api-key"
export ORQESTRA_IMAGE_REGISTRY="ghcr.io/example/orqestra"
export ORQESTRA_IMAGE_TAG="ci"
export ORQESTRA_POSTGRES_DIGEST="sha256:0000000000000000000000000000000000000000000000000000000000000000"
export ORQESTRA_CONTROL_DIGEST="sha256:1111111111111111111111111111111111111111111111111111111111111111"
export ORQESTRA_WEB_DIGEST="sha256:2222222222222222222222222222222222222222222222222222222222222222"
export ORQESTRA_AUDIT_WORM_BUCKET="ci-audit-worm"
export ORQESTRA_CADDY_IMAGE="caddy:2.10.2@sha256:0000000000000000000000000000000000000000000000000000000000000000"
export TEMPORAL_DB_PASSWORD="compose-validation-only"
export TEMPORAL_DB_PASSWORD_FILE="$tmp_dir/temporal-db-password"

docker compose config --quiet
docker compose -f docker-compose.yml -f docker-compose.prod.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.wave2-temporal.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.staging.yml config --quiet
