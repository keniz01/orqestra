#!/usr/bin/env bash
# Bring up the production-like local stack and provision initial tenants.
#
# The stack exercises the dynamic runtime path: tenant bindings live in the
# control-plane PostgreSQL, not in a static JSON file. Tenants are provisioned
# after startup via the provisioning CLI, without editing .env or restarting
# any service.
#
# Usage:
#   ./scripts/local-stack.sh up [--control-replicas N] [--web-replicas N]
#   ./scripts/local-stack.sh down
#   ./scripts/local-stack.sh status
#
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

CONTROL_REPLICAS=2
WEB_REPLICAS=2

while (($#)); do
  case "$1" in
    --control-replicas)
      CONTROL_REPLICAS="$2"; shift 2 ;;
    --web-replicas)
      WEB_REPLICAS="$2"; shift 2 ;;
    up|down|restart|status)
      ACTION="$1"; shift ;;
    -h|--help)
      sed -n '1,25p' "$0"
      exit 0 ;;
    *)
      printf 'Unknown argument: %s\n' "$1" >&2; exit 2 ;;
  esac
done

ACTION="${ACTION:-up}"

COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.staging.yml \
         -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml)

require_env_files() {
  local missing=()
  for v in POSTGRES_PASSWORD_FILE REDIS_PASSWORD_FILE \
           ORQESTRA_OIDC_ISSUER_FILE ORQESTRA_OIDC_CLIENT_ID_FILE \
           ORQESTRA_OIDC_CLIENT_SECRET_FILE ORQESTRA_CONTROL_DATABASE_DSN_FILE \
           ORQESTRA_TENANT_DATABASES_FILE; do
    if [[ -z "${!v:-}" ]]; then missing+=("$v"); fi
  done
  if ((${#missing[@]})); then
    printf 'Missing required environment: %s\n' "${missing[*]}" >&2
    printf 'Set them from .env.example or export them before running.\n' >&2
    exit 1
  fi
}

wait_for_health() {
  local service="$1" timeout="${2:-120}" deadline
  deadline=$((SECONDS + timeout))
  while ((SECONDS < deadline)); do
    if docker compose -f docker-compose.yml -f docker-compose.staging.yml \
       -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
       ps --filter "name=orqestra-${service}-1" --format "{{.Status}}" 2>/dev/null \
       | grep -q "healthy"; then
      return 0
    fi
    sleep 2
  done
  printf 'Service %s did not become healthy within %ss\n' "$service" "$timeout" >&2
  exit 1
}

apply_migrations() {
  printf 'Applying database migrations...\n'
  local migration
  for migration in migrations/*.sql; do
    docker compose -f docker-compose.yml -f docker-compose.staging.yml \
       -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
       exec -T postgres psql -v ON_ERROR_STOP=1 \
       -U "${POSTGRES_USER:-orqestra}" -d "${POSTGRES_DB:-orqestra}" \
       -f "/migrations/$(basename "$migration")" >/dev/null
  done
}

provision_tenant() {
  local org="$1" database="$2" target="$3" secret_ref="$4" status="${5:-active}"
  local dsn_file="${SECRETS_DIR}/control_database_dsn.txt"
  local dsn
  dsn="$(cat "$dsn_file")"
  printf 'Provisioning tenant %s/%s...\n' "$org" "$database"
  python3 scripts/provision-tenant.py \
    --dsn "$dsn" --org "$org" --database "$database" \
    --target "$target" --secret-ref "$secret_ref" --status "$status"
}

case "$ACTION" in
  up)
    require_env_files
    printf 'Validating compose configuration...\n'
    "${COMPOSE[@]}" config --quiet >/dev/null

    printf 'Building control and web images...\n'
    "${COMPOSE[@]}" build control web

    printf 'Starting local stack...\n'
    "${COMPOSE[@]}" up -d --wait \
      --scale "control=$CONTROL_REPLICAS" \
      --scale "web=$WEB_REPLICAS"

    wait_for_health postgres
    wait_for_health redis
    wait_for_health opa
    wait_for_health ministack

    apply_migrations

    printf 'Waiting for control readiness...\n'
    for _ in $(seq 1 30); do
      if docker compose -f docker-compose.yml -f docker-compose.staging.yml \
         -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
         exec -T control python -c \
         'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/readyz", timeout=3)' \
         >/dev/null 2>&1; then
        break
      fi
      sleep 2
    done

    # Provision initial tenants dynamically (no .env edits, no restart)
    provision_tenant org-1 analytics \
      "postgresql://postgres:5432/org1_analytics" \
      "connectors/org-1/analytics"
    provision_tenant org-2 warehouse \
      "postgresql://postgres:5432/org2_warehouse" \
      "connectors/org-2/warehouse"
    provision_tenant org-3 catalog \
      "postgresql://postgres:5432/org3_catalog" \
      "connectors/org-3/catalog"

    printf 'Local stack is healthy at http://127.0.0.1:8080\n'
    ;;
  down)
    "${COMPOSE[@]}" down --volumes --remove-orphans
    docker compose -p orqestra-secrets -f docker-compose.wave2-secrets.yml \
      down --remove-orphans
    ;;
  restart)
    "${COMPOSE[@]}" restart
    ;;
  status)
    "${COMPOSE[@]}" ps
    ;;
  *)
    printf 'Unknown action: %s\n' "$ACTION" >&2; exit 2 ;;
esac
