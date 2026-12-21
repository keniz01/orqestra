#!/usr/bin/env bash
set -euo pipefail

tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT

printf 'temporal-ci-password\n' >"$tmp_dir/temporal-db-password"

export TEMPORAL_DB_PASSWORD_FILE="$tmp_dir/temporal-db-password"
export TEMPORAL_DB_PASSWORD="compose-validation-only"
export OPENMETADATA_DB_USER="openmetadata"
export OPENMETADATA_DB_PASSWORD="compose-validation-only"
export OPENMETADATA_DB_HOST="metadata-db.example.test"
export OPENMETADATA_SEARCH_HOST="metadata-search.example.test"
export OPENMETADATA_SEARCH_USER="metadata-search"
export OPENMETADATA_SEARCH_PASSWORD="compose-validation-only"
export OPENMETADATA_PIPELINE_ENDPOINT="https://metadata-pipeline.example.test"
export RUSTFS_ACCESS_KEY="compose-validation-only"
export RUSTFS_SECRET_KEY="compose-validation-only"

docker compose -f docker-compose.wave2-secrets.yml config --quiet
docker compose -f docker-compose.wave2-presidio.yml config --quiet
docker compose -f docker-compose.wave2-worm.yml config --quiet
docker compose -f docker-compose.wave2-openmetadata.yml config --quiet
printf 'Wave 2 infrastructure Compose validation passed.\n'
