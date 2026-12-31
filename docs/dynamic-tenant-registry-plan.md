# Dynamic Tenant Registry Implementation Plan

## Goal

Replace the static `tenant_databases.json` runtime registry with a durable,
versioned control-plane registry while retaining the JSON file as a local
bootstrap/import format.

Target runtime:

```text
Authenticated tenant
    -> control-plane binding repository
    -> tenant/database authorization
    -> versioned binding cache
    -> secret-manager lookup
    -> read-only connector
```

The local environment must exercise this same runtime path as production as
closely as practical. Static configuration must not be used as evidence of
dynamic tenant scalability.

## 1. Define the Runtime Contract

Define the binding lifecycle and consistency rules before implementation.

### Binding model

Each tenant database binding should contain:

```text
org_id
database_id
connector_type
target
secret_ref
status
configuration_version
created_at
updated_at
```

Recommended statuses:

```text
provisioning
active
disabled
retiring
```

### Required behavior

| Event | Required behavior |
|---|---|
| New binding | Usable only after target and secret validation |
| Disabled binding | New requests fail closed |
| Secret rotation | New connections use the new secret without application restart |
| Target change | New connections use the new target; in-flight work follows a documented drain policy |
| Binding deletion | New work is rejected; historical audit records remain |
| Registry unavailable | Unknown or uncached bindings fail closed |
| Stale cache | Bounded by an explicit TTL/version policy |
| Replica disagreement | Detectable through binding version and metrics/readiness |

### Deliverables

- Binding lifecycle specification.
- Repository protocol.
- Cache consistency policy.
- Error classification.
- Ownership model for provisioning, rotation, and decommissioning.

## 2. Add the Durable Control-Plane Registry

Add a new migration following the existing `migrations/001` through
`migrations/008` pattern.

Suggested table:

```text
tenant_database_bindings
```

Required properties:

- Composite uniqueness on `(org_id, database_id)`.
- Explicit tenant ownership.
- Forced RLS.
- Tenant-scoped policies using `app.org_id`.
- Unique `secret_ref`, or an equivalent uniqueness rule.
- Validated status values.
- Monotonic `configuration_version`.
- Audit timestamps.
- No password or credential columns.
- No unrestricted arbitrary connector configuration.

Consider a separate `tenants` table if tenant lifecycle, suspension, plan
limits, or deployment-cell assignment will be managed later.

Add a durable binding-event table if notifications need replay and recovery.

### Deliverables

- New SQL migration.
- RLS policies and forced-RLS checks.
- Indexes for `(org_id, database_id, status)`.
- Migration tests.
- Update to `docs/tenant-isolation-inventory.md`.
- Update to `scripts/provision-postgres-roles.sql` if required.

## 3. Add Repository Interfaces and PostgreSQL Implementation

Add a repository abstraction rather than allowing request handlers to query the
registry directly.

Suggested runtime protocol:

```python
class TenantBindingRepository(Protocol):
    def get_binding(
        self,
        principal: Principal,
        database_id: str,
    ) -> TenantBinding:
        ...

    def list_active_bindings(
        self,
        principal: Principal,
    ) -> tuple[TenantBinding, ...]:
        ...

    def get_version(self, org_id: str) -> int:
        ...
```

Keep administrative operations separate from runtime operations:

```python
class TenantBindingAdminRepository(Protocol):
    def create_binding(...) -> TenantBinding:
        ...

    def update_binding(...) -> TenantBinding:
        ...

    def disable_binding(...) -> None:
        ...
```

The implementation should replace or sit behind:

- `TenantBindingRegistry` in `packages/execution_kernel/execution_kernel/tenant.py`.
- `_tenant_bindings()` in `packages/control_api/control_api/server.py`.
- `SourceDatabaseResolver` construction in `build_capability_executor()`.

The existing `TenantBindingRegistry.replace()` behavior can remain as a cache
operation, but runtime resolution must be backed by the repository.

### Required tests

- Unit tests with a fake repository.
- PostgreSQL integration tests.
- Unknown tenant rejection.
- Unknown database rejection.
- Disabled binding rejection.
- Cross-tenant lookup rejection.
- Malformed binding rejection.
- Missing secret-reference rejection.

## 4. Build Tenant Provisioning

Add an operator-facing provisioning workflow. Production startup must not create
database roles or silently provision tenant infrastructure.

Suggested command:

```bash
python3 scripts/provision-tenant.py \
  --org org-1 \
  --database analytics \
  --target postgresql://analytics-db:5432/analytics \
  --secret-ref connectors/org-1/analytics
```

The command should:

1. Validate tenant and database identifiers.
2. Validate the target format and connector type.
3. Ensure the secret exists, or require an explicit bootstrap mode.
4. Create or verify the tenant-scoped read-only database role.
5. Register the control-plane binding.
6. Publish a binding-change event.
7. Verify the binding through the runtime resolver.
8. Emit redacted audit evidence.

Provisioning must be idempotent and must roll back or leave an explicitly
recoverable state when secret creation or registry insertion fails.

For local staging, the same workflow should provision local databases or
schemas, read-only users, emulator secrets, and control-plane rows.

Add a disable/decommission command that preserves historical audit records.

## 5. Keep `tenant_databases.json` as Bootstrap Only

Change the semantics and documentation of the JSON file. It must no longer be
described as the runtime registry.

It may retain the current target-only format, or use an explicit format:

```json
{
  "org-1": {
    "analytics": {
      "target": "postgresql://analytics-db:5432/analytics",
      "secret_ref": "connectors/org-1/analytics"
    }
  }
}
```

Add an importer:

```bash
python3 scripts/import-tenant-bindings.py \
  --file secrets/tenant_databases.json \
  --mode local
```

The importer must:

- validate the complete file before writes;
- reject duplicate mappings;
- reject credentials in targets;
- validate secret references;
- support a dry-run plan;
- apply changes atomically where possible;
- produce a summary without secret values;
- fail before partial writes when validation fails.

Production-like mode must require the control-plane registry. It must not
silently fall back to the JSON file when the registry is unavailable.

## 6. Implement Versioned Runtime Caching

Add a bounded cache around the repository. The cache is an optimization, not a
second source of truth.

Recommended initial policy:

- Cache key: `(org_id, database_id)`.
- Cache value: binding plus `configuration_version`.
- Short TTL for active bindings.
- No negative caching, or only very short negative caching.
- Immediate invalidation for disabled bindings when an event is received.
- Cache miss queries the repository.
- Repository failure fails closed for uncached bindings.
- Cached entries never authorize another tenant.

Every update must increment `configuration_version`.

Use a durable binding-event table plus a low-latency notification channel and
periodic reconciliation. PostgreSQL `LISTEN/NOTIFY` is suitable for local
development; Redis pub/sub may be used where already operational. Notifications
alone are insufficient because they can be missed during restart or outage.

### Deliverables

- Versioned cache.
- Invalidation subscriber.
- Reconciliation loop.
- Cache and propagation-latency metrics.
- Missed-notification tests.
- Restart-recovery tests.
- Stale-cache and disabled-binding tests.

## 7. Change Application Startup and Services

Remove tenant binding construction from process startup as the authoritative
path.

Replace:

```text
parse ORQESTRA_TENANT_DATABASES
    -> build every TenantBinding
    -> initialize runtime
```

With:

```text
initialize global services
    -> initialize binding repository
    -> initialize cache/invalidation
    -> initialize execution kernel
    -> resolve tenant bindings per request/work item
```

Control API and Temporal workers must use the same resolver implementation.

Important behavior:

- HTTP requests resolve using the authenticated tenant.
- Temporal workers resolve using trusted workflow tenant identity.
- Scheduled workflows revalidate binding status at execution time.
- Long-running workflows do not assume a binding remains active forever.
- Worker retries distinguish transient registry failure from permanent denial.
- Embedding workers use registry data only for permitted tenant-scoped work.

Readiness should verify control-plane database, registry schema, secret-manager
configuration, and invalidation/reconciliation health. It should not require
every tenant database to be reachable.

## 8. Build Production-Like Local Deployment

The local stack must exercise the dynamic runtime path.

Required services:

- Control-plane PostgreSQL.
- Redis.
- OPA.
- Temporal and Temporal worker.
- Local Secrets Manager emulator.
- At least two tenant database instances or isolated tenant schemas.
- Two control replicas.
- Two web replicas.
- Optional embedding workers.
- Provisioning/import command.

Use the existing local secret-manager emulator and Compose overlays rather than
introducing a second secret mechanism.

Required scenarios:

- Provision a tenant while replicas serve traffic.
- Query through both control replicas.
- Verify tenant A cannot access tenant B.
- Disable a tenant while requests are active.
- Rotate a tenant database secret.
- Change a tenant target.
- Restart one replica during a binding update.
- Stop notifications and verify reconciliation.
- Stop the secret manager and verify fail-closed behavior for uncached secrets.
- Stop one tenant database and verify unrelated tenants remain available.
- Add a third tenant without changing `.env` or restarting the application.

## 9. Add Failure, Security, and Capacity Tests

Organize tests by production failure mode.

### Unit tests

- Identifier, target, and secret-reference validation.
- Status transitions.
- Version increments.
- Cache hit/miss behavior.
- Invalidation and duplicate notification handling.
- Unknown tenant/database rejection.

### PostgreSQL integration tests

- Forced RLS on binding tables.
- Cross-tenant repository access denied.
- Runtime and administrative access separation.
- Optimistic version conflicts.
- Event persistence.
- Transaction rollback.

### Secret-manager tests

- Missing secrets.
- Malformed secrets.
- Secret rotation.
- Secret-manager outage.
- Unauthorized secret reference.
- No credential values in errors, logs, or audit payloads.

### Multi-replica tests

- Both replicas observe a new binding.
- Both replicas stop using a disabled binding.
- Both replicas converge after a missed notification.
- Replica restart loads current state.
- No replica falls back to stale static JSON.

### Capacity tests

Extend `scripts/capacity_smoke.py` or add a dedicated harness to measure:

- binding lookup latency;
- cache hit rate;
- registry database load;
- secret-manager request rate;
- connection pool utilization;
- tenant fairness under load;
- onboarding latency;
- invalidation propagation latency.

Exercise at least 10 tenants, 100 tenants, and 1,000 synthetic bindings. The
goal is to expose scaling behavior, not to claim laptop hardware represents
production capacity.

## 10. Update Documentation and Operational Runbooks

Clearly distinguish:

```text
Static bootstrap file
Durable control-plane registry
External secret manager
```

Update:

- `README.md`.
- `docs/deployment.md`.
- `docs/tenant-isolation-inventory.md`.
- `docs/durable-control-plane-repositories.md`.
- `docs/network-egress-allowlist.md`.
- Security hardening documentation.
- Local staging completion record.
- Production provisioning and rotation runbook.

Document what local staging proves and does not prove. Local evidence should
cover dynamic onboarding, replica convergence, secret rotation, disabled binding
enforcement, cross-tenant isolation, registry outage behavior, tenant database
failure isolation, and restart recovery. It should not claim cloud IAM,
production network-policy, production-capacity, multi-region, or production
secret-manager evidence.

# Parallel Workstreams

## Workstream A: Architecture and Security

Owns:

- Runtime contract.
- Lifecycle state machine.
- Authorization boundaries.
- Cache consistency policy.
- Secret-manager access model.
- Failure semantics.

Blocks the final repository API, migration details, and acceptance criteria.

## Workstream B: Database and Control Plane

Owns:

- Migrations.
- Binding tables.
- RLS.
- Indexes.
- Event table.
- PostgreSQL repository.

Depends on Workstream A's data contract.

## Workstream C: Runtime Resolution

Owns:

- Repository protocol.
- `TenantBindingRegistry` cache evolution.
- Execution-kernel integration.
- Source-to-database resolution.
- Shared control/worker resolver.

Depends on Workstream A and a provisional repository interface.

## Workstream D: Provisioning and Secrets

Owns:

- Tenant provisioning CLI.
- Secret-manager writes and reads.
- Read-only database role setup.
- Rotation and disable workflows.
- Bootstrap-file importer.

Depends on Workstream A, Workstream B's schema, and the existing emulator.

## Workstream E: Invalidation and Operations

Owns:

- Event publication.
- Notification subscriber.
- Reconciliation loop.
- Cache metrics.
- Readiness and observability.

Depends on Workstream B's event schema and Workstream C's cache interface.

## Workstream F: Local Production-Like Environment

Owns:

- Multi-tenant database fixtures.
- Compose overlays.
- Replica orchestration.
- Local provisioning flow.
- Dynamic onboarding scenarios.

Depends on Workstream D's provisioning path and Workstream C's resolver.

## Workstream G: Verification and Documentation

Owns:

- Unit and integration tests.
- Security-negative tests.
- Multi-replica tests.
- Capacity tests.
- Runbooks and architecture documentation.

Can begin with contract tests and completes after integration.

# Dependency Sequence

```text
A: Contract and lifecycle rules
        |
        +--> B: Schema and repository
        |        |
        |        +--> C: Runtime resolver
        |        |        |
        |        |        +--> E: Cache invalidation
        |        |        +--> F: Production-like deployment
        |        |
        |        +--> D: Provisioning and bootstrap import
        |
        +--> G: Contract and security tests

C + D + E
        |
        +--> Application startup migration

Application migration + F
        |
        +--> Multi-replica acceptance

All implementation streams
        |
        +--> Capacity verification and final documentation
```

# Delivery Milestones

## Milestone 1: Contract and Schema

Complete lifecycle rules, the migration, RLS, repository protocol, and contract
tests.

Exit condition: the control plane can store and safely retrieve tenant bindings
without using the static file.

## Milestone 2: Runtime Lookup

Complete the PostgreSQL repository, runtime resolver, execution-kernel
integration, and disabled/missing/cross-tenant behavior.

Exit condition: a running application resolves bindings from the control-plane
database.

## Milestone 3: Provisioning

Complete the provisioning CLI, local secret-manager integration, read-only role
setup, and bootstrap-file import.

Exit condition: a new tenant can be onboarded without editing `.env` or
restarting the application.

## Milestone 4: Replica Convergence

Complete the versioned cache, invalidation, reconciliation, restart recovery,
and metrics.

Exit condition: two control replicas converge on new, changed, and disabled
bindings.

## Milestone 5: Production-Like Local Stack

Complete multiple tenant databases, two control replicas, dynamic provisioning,
secret rotation, and failure injection.

Exit condition: local staging exercises the intended production runtime path.

## Milestone 6: Verification and Operational Sign-Off

Complete security-negative tests, capacity smoke tests, outage tests,
documentation, and deployment/rollback runbooks.

Exit condition: the repository demonstrates dynamic tenant lifecycle behavior,
not only static tenant isolation.

# Definition of Done

- Production runtime does not require `ORQESTRA_TENANT_DATABASES_FILE`.
- Static JSON is documented and implemented as bootstrap/import only.
- Runtime bindings are stored in the control plane.
- Binding metadata contains no credentials.
- Credentials remain in the external secret manager.
- Runtime lookups are tenant-scoped and fail closed.
- Binding tables use forced RLS.
- Binding updates have monotonic versions.
- Multiple replicas converge after binding changes.
- Missed invalidation notifications are repaired by reconciliation.
- Secret rotation does not require application restart.
- Disabled bindings stop new work.
- Registry outage behavior is tested.
- Tenant database outage does not automatically disable unrelated tenants.
- Local onboarding works without editing `.env`.
- Local tests use multiple control replicas.
- Cross-tenant negative tests pass.
- Capacity tests measure registry and secret-manager behavior.
- Documentation distinguishes bootstrap configuration from runtime state.
- `./scripts/verify` and `python3 scripts/ship-check --ci` pass for the completed changes.

## Critical Acceptance Scenario

```text
Start two control replicas.
Provision a new tenant.
Do not restart either replica.
Rotate its secret.
Disable and re-enable its binding.
Restart one replica during the process.
Verify both replicas converge and no cross-tenant access is possible.
```

This scenario is stronger evidence of scalable tenant operations than loading a
larger static JSON file.
