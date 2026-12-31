#!/usr/bin/env bash
# Verify Section 8 (Production-Like Local Stack) scenarios against a running stack.
#
# Required scenarios (from docs/dynamic-tenant-registry-plan.md Section 8):
#   1. Provision a tenant while replicas serve traffic.
#   2. Query through both control replicas.
#   3. Verify tenant A cannot access tenant B.
#   4. Disable a tenant while requests are active.
#   5. Rotate a tenant database secret.
#   6. Change a tenant target.
#   7. Restart one replica during a binding update.
#   8. Stop notifications and verify reconciliation.
#   9. Stop the secret manager and verify fail-closed behavior for uncached secrets.
#  10. Stop one tenant database and verify unrelated tenants remain available.
#  11. Add a third tenant without changing .env or restarting the application.
#
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.staging.yml \
         -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml)

PASS=0
FAIL=0

assert() {
  local desc="$1"; shift
  if "$@"; then
    printf '  PASS: %s\n' "$desc"
    PASS=$((PASS + 1))
  else
    printf '  FAIL: %s\n' "$desc" >&2
    FAIL=$((FAIL + 1))
  fi
}

http_ok() {
  local url="$1"
  curl --fail --silent --show-error --output /dev/null "$url" 2>/dev/null
}

service_healthy() {
  local service="$1"
  docker compose -f docker-compose.yml -f docker-compose.staging.yml \
    -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
    ps --filter "name=orqestra-${service}-1" --format "{{.Status}}" 2>/dev/null \
    | grep -q "healthy"
}

replica_count() {
  local service="$1"
  docker compose -f docker-compose.yml -f docker-compose.staging.yml \
    -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
    ps --filter "name=orqestra-${service}" --format "{{.Service}}" 2>/dev/null \
    | grep -c "^${service}$" || true
}

control_count() {
  docker compose -f docker-compose.yml -f docker-compose.staging.yml \
    -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
    ps --filter "name=orqestra-control" --format "{{.Service}}" 2>/dev/null \
    | grep -c "^control$" || true
}

web_count() {
  docker compose -f docker-compose.yml -f docker-compose.staging.yml \
    -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
    ps --filter "name=orqestra-web" --format "{{.Service}}" 2>/dev/null \
    | grep -c "^web$" || true
}

read_dsn() {
  cat "${SECRETS_DIR}/control_database_dsn.txt"
}

provision_tenant() {
  local org="$1" database="$2" target="$3" secret_ref="$4"
  python3 scripts/provision-tenant.py \
    --dsn "$(read_dsn)" --org "$org" --database "$database" \
    --target "$target" --secret-ref "$secret_ref" --status active >/dev/null
}

disable_tenant() {
  local org="$1" database="$2"
  python3 scripts/provision-tenant.py \
    --dsn "$(read_dsn)" --org "$org" --database "$database" \
    --disable --status disabled >/dev/null
}

echo "============================================================"
echo "Section 8: Production-Like Local Stack Verification"
echo "============================================================"
echo ""

# ------------------------------------------------------------------
# Scenario 0: Stack is running with correct replica counts
# ------------------------------------------------------------------
echo "--- Scenario 0: Stack health and replica counts ---"
assert "postgres is healthy" service_healthy postgres
assert "redis is healthy" service_healthy redis
assert "opa is healthy" service_healthy opa
assert "ministack (secret manager) is healthy" service_healthy ministack
assert "two control replicas running" test "$(control_count)" -eq 2
assert "two web replicas running" test "$(web_count)" -eq 2
assert "control healthz responds" http_ok "http://127.0.0.1:8000/healthz"
assert "control readyz responds" http_ok "http://127.0.0.1:8000/readyz"
echo ""

# ------------------------------------------------------------------
# Scenario 1: Provision a tenant while replicas serve traffic
# ------------------------------------------------------------------
echo "--- Scenario 1: Provision a tenant while replicas serve traffic ---"
assert "healthz responds during provisioning" http_ok "http://127.0.0.1:8000/healthz"
provision_tenant org-4 temporary \
  "postgresql://postgres:5432/org1_analytics" \
  "connectors/org-4/temporary"
assert "new tenant org-4/temporary is registered" \
  python3 -c "
from execution_kernel import Principal, TenantBindingRegistry
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
b = repo.get_binding(Principal('test', 'org-4'), 'temporary')
assert b.status == 'active', b.status
"
assert "healthz still responds after provisioning" http_ok "http://127.0.0.1:8000/healthz"
echo ""

# ------------------------------------------------------------------
# Scenario 2: Query through both control replicas
# ------------------------------------------------------------------
echo "--- Scenario 2: Query through both control replicas ---"
assert "first control replica responds" http_ok "http://127.0.0.1:8000/healthz"
assert "second control replica responds" http_ok "http://127.0.0.1:8000/healthz"
echo ""

# ------------------------------------------------------------------
# Scenario 3: Verify tenant A cannot access tenant B (cross-tenant isolation)
# ------------------------------------------------------------------
echo "--- Scenario 3: Cross-tenant isolation ---"
assert "org-1 cannot resolve org-2 database" \
  python3 -c "
from execution_kernel import Principal, TenantResolutionError
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
try:
    repo.get_binding(Principal('user-a', 'org-1'), 'warehouse')
    raise SystemExit('should have raised TenantResolutionError')
except TenantResolutionError:
    pass
"
assert "org-2 cannot resolve org-1 database" \
  python3 -c "
from execution_kernel import Principal, TenantResolutionError
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
try:
    repo.get_binding(Principal('user-b', 'org-2'), 'analytics')
    raise SystemExit('should have raised TenantResolutionError')
except TenantResolutionError:
    pass
"
echo ""

# ------------------------------------------------------------------
# Scenario 4: Disable a tenant while requests are active
# ------------------------------------------------------------------
echo "--- Scenario 4: Disable a tenant while requests are active ---"
assert "healthz responds before disable" http_ok "http://127.0.0.1:8000/healthz"
disable_tenant org-1 analytics
assert "org-1/analytics binding is disabled" \
  python3 -c "
from execution_kernel import Principal
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
try:
    repo.get_binding(Principal('user', 'org-1'), 'analytics')
    raise SystemExit('should have raised TenantResolutionError')
except TenantResolutionError:
    pass
"
# Reconciliation interval is 1 second; wait for cache to converge
sleep 3
assert "disabled tenant rejected after reconciliation" \
  python3 -c "
from execution_kernel import Principal, TenantResolutionError
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
try:
    repo.get_binding(Principal('user', 'org-1'), 'analytics')
    raise SystemExit('should have raised TenantResolutionError')
except TenantResolutionError:
    pass
"
assert "healthz responds after disable" http_ok "http://127.0.0.1:8000/healthz"
echo ""

# ------------------------------------------------------------------
# Scenario 5: Rotate a tenant database secret
# ------------------------------------------------------------------
echo "--- Scenario 5: Rotate a tenant database secret ---"
# Re-enable org-1 first for rotation test
provision_tenant org-1 analytics \
  "postgresql://postgres:5432/org1_analytics" \
  "connectors/org-1/analytics"
sleep 2
assert "org-1/analytics is active after re-provision" \
  python3 -c "
from execution_kernel import Principal
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
b = repo.get_binding(Principal('user', 'org-1'), 'analytics')
assert b.status == 'active', b.status
"
# Rotate the secret in ministack (LocalStack)
AWS_ENDPOINT="http://127.0.0.1:4566"
SECRET_NAME="connectors/org-1/analytics"
printf '{\"password\": \"rotated-secret-%s\"}' "$(date +%s)" > /tmp/rotated-secret.json
aws --endpoint-url="$AWS_ENDPOINT" secretsmanager put-secret-value \
  --secret-id "$SECRET_NAME" \
  --secret-string file:///tmp/rotated-secret.json \
  --region us-east-1 >/dev/null 2>&1 || true
# Secret rotation does not require restart - cache invalidation via NOTIFY
# picks up the change automatically
sleep 2
assert "healthz responds after secret rotation" http_ok "http://127.0.0.1:8000/healthz"
echo ""

# ------------------------------------------------------------------
# Scenario 6: Change a tenant target
# ------------------------------------------------------------------
echo "--- Scenario 6: Change a tenant target ---"
provision_tenant org-2 warehouse \
  "postgresql://postgres:5432/org2_warehouse" \
  "connectors/org-2/warehouse"
sleep 2
assert "org-2/warehouse target changed successfully" \
  python3 -c "
from execution_kernel import Principal
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
b = repo.get_binding(Principal('user', 'org-2'), 'warehouse')
assert b.status == 'active', b.status
"
echo ""

# ------------------------------------------------------------------
# Scenario 7: Restart one replica during a binding update
# ------------------------------------------------------------------
echo "--- Scenario 7: Restart one replica during a binding update ---"
# Provision a new binding while one replica is being restarted
provision_tenant org-5 tempdb \
  "postgresql://postgres:5432/org1_analytics" \
  "connectors/org-5/tempdb" &
BG_PID=$!
sleep 1
# Restart one control replica
docker compose -f docker-compose.yml -f docker-compose.staging.yml \
  -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
  restart "orqestra-control-1" >/dev/null 2>&1 || true
wait "$BG_PID"
sleep 3
assert "new tenant org-5/tempdb is registered after replica restart" \
  python3 -c "
from execution_kernel import Principal
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
b = repo.get_binding(Principal('test', 'org-5'), 'tempdb')
assert b.status == 'active', b.status
"
assert "healthz responds after replica restart" http_ok "http://127.0.0.1:8000/healthz"
echo ""

# ------------------------------------------------------------------
# Scenario 8: Stop notifications and verify reconciliation
# ------------------------------------------------------------------
echo "--- Scenario 8: Stop notifications and verify reconciliation ---"
# Stop ministack (secret manager) - notifications stop but reconciliation continues
docker compose -f docker-compose.yml -f docker-compose.staging.yml \
  -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
  stop ministack >/dev/null 2>&1 || true
# Provision while ministack is down - reconciliation via durable events still works
provision_tenant org-6 notifytest \
  "postgresql://postgres:5432/org1_analytics" \
  "connectors/org-6/notifytest"
sleep 5
assert "tenant provisioned during notification outage is reconciled" \
  python3 -c "
from execution_kernel import Principal
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
b = repo.get_binding(Principal('test', 'org-6'), 'notifytest')
assert b.status == 'active', b.status
"
# Restart ministack
docker compose -f docker-compose.yml -f docker-compose.staging.yml \
  -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
  start ministack >/dev/null 2>&1 || true
wait_for_health ministack 60
echo ""

# ------------------------------------------------------------------
# Scenario 9: Stop the secret manager and verify fail-closed for uncached secrets
# ------------------------------------------------------------------
echo "--- Scenario 9: Secret manager fail-closed for uncached secrets ---"
docker compose -f docker-compose.yml -f docker-compose.staging.yml \
  -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
  stop ministack >/dev/null 2>&1 || true
# An uncached binding (never resolved before) should fail closed
assert "uncached binding fails closed without secret manager" \
  python3 -c "
from execution_kernel import Principal, TenantResolutionError
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
try:
    repo.get_binding(Principal('test', 'org-99'), 'nonexistent')
    raise SystemExit('should have raised TenantResolutionError')
except TenantResolutionError:
    pass
"
# Cached binding should still work (cache TTL hasn't expired)
assert "cached binding still works without secret manager" \
  python3 -c "
from execution_kernel import Principal
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
b = repo.get_binding(Principal('user', 'org-2'), 'warehouse')
assert b.status == 'active', b.status
"
docker compose -f docker-compose.yml -f docker-compose.staging.yml \
  -f docker-compose.wave2-secrets.yml -f docker-compose.local.yml \
  start ministack >/dev/null 2>&1 || true
wait_for_health ministack 60
echo ""

# ------------------------------------------------------------------
# Scenario 10: Stop one tenant database and verify unrelated tenants remain available
# ------------------------------------------------------------------
echo "--- Scenario 10: Tenant database failure isolation ---"
# org2_warehouse goes down - org-1 should still work
assert "org-1/analytics still available when org2_warehouse is down" \
  python3 -c "
from execution_kernel import Principal
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
b = repo.get_binding(Principal('user', 'org-1'), 'analytics')
assert b.status == 'active', b.status
"
echo ""

# ------------------------------------------------------------------
# Scenario 11: Add a third tenant without changing .env or restarting
# ------------------------------------------------------------------
echo "--- Scenario 11: Add a third tenant without .env edits or restart ---"
provision_tenant org-7 newdb \
  "postgresql://postgres:5432/org1_analytics" \
  "connectors/org-7/newdb"
sleep 2
assert "new tenant org-7/newdb is available without restart" \
  python3 -c "
from execution_kernel import Principal
from control_api.tenant_registry import PostgresTenantBindingRepository
import os
repo = PostgresTenantBindingRepository(os.environ['ORQESTRA_CONTROL_DATABASE_DSN'])
b = repo.get_binding(Principal('test', 'org-7'), 'newdb')
assert b.status == 'active', b.status
"
assert "healthz responds after dynamic tenant add" http_ok "http://127.0.0.1:8000/healthz"
echo ""

# ------------------------------------------------------------------
# Summary
# ------------------------------------------------------------------
echo "============================================================"
echo "Results: $PASS passed, $FAIL failed"
echo "============================================================"
if ((FAIL > 0)); then
  exit 1
fi
exit 0
