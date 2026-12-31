# Dynamic Tenant Registry Implementation Plan

## Delivery Approach

Implementation is organized into non-overlapping workstreams with explicit
dependency gates. Shared contracts and lifecycle integration have one owner at
a time; parallel work is limited to separate files and stable interfaces.

### Workstream A: Runtime Contract and Cache

Owns the runtime binding contract, version-aware cache behavior, and resolver
tests.

Primary boundaries:

- `packages/execution_kernel/execution_kernel/contracts.py`;
- `packages/execution_kernel/execution_kernel/tenant.py`;
- execution-kernel tenant/cache tests.

Deliverables:

- Typed binding-change event contract.
- Cache entries that retain `configuration_version`.
- Idempotent application of duplicate and out-of-order events.
- Immediate invalidation for `disabled`, `retiring`, and removed bindings.
- Explicit stale-cache and registry-outage semantics.
- Cache hit, miss, invalidation, and version-mismatch metric hooks.

Acceptance criteria:

- Cache keys remain tenant-qualified by `(org_id, database_id)`.
- Cached entries never authorize another tenant.
- Unknown or uncached bindings fail closed when the registry is unavailable.
- Disabled bindings stop new work within the documented TTL/event bound.

### Workstream B: Provisioning and Administration

Owns administrative binding operations, provisioning, bootstrap import, disable,
decommission, and binding-aware rotation orchestration.

Primary boundaries:

- A new control-plane admin repository/service module.
- `scripts/provision-tenant.py`.
- `scripts/import-tenant-bindings.py`.
- Provisioning and rotation tests.

Deliverables:

- Separate `TenantBindingAdminRepository` protocol and PostgreSQL adapter.
- Idempotent create/update/disable/retire operations.
- Optimistic configuration-version conflict handling.
- Secret existence, shape, target, and connector validation.
- Runtime resolver verification after provisioning.
- Redacted provisioning audit evidence.
- Disable/decommission workflow that preserves history.
- Secret rotation orchestration that revalidates the binding and publishes a
  versioned change.

Acceptance criteria:

- A tenant can be onboarded without editing `.env` or restarting application
  processes.
- Missing or malformed secrets fail before an `active` binding is written.
- Binding rows and durable binding events are committed atomically.
- Repeating the same provisioning request is safe and idempotent.
- No credential values appear in output, logs, audit records, or registry rows.

### Workstream C: Event Convergence and Reconciliation

Owns event publication, notification delivery, cache convergence, reconciliation,
metrics, and readiness health.

Primary boundaries:

- A dedicated convergence service/module around the runtime registry.
- PostgreSQL `LISTEN/NOTIFY` adapter initially.
- Reconciliation and convergence tests.
- Convergence metrics and readiness integration.

Deliverables:

- Durable event publication after committed binding mutations.
- Reconnecting notification subscriber.
- Periodic durable reconciliation and restart recovery.
- Version disagreement detection and repair.
- Immediate disabled-binding invalidation when an event is received.
- Cache propagation-latency and reconciliation-health metrics.
- Convergence health included in `/readyz`.
- Shared lifecycle behavior for HTTP control services and Temporal workers.

Acceptance criteria:

- Binding changes propagate without process restart.
- Missed notifications are repaired from durable state.
- Duplicate and out-of-order notifications are harmless.
- Replica disagreement is observable through metrics and readiness.
- Notifications are treated as an optimization; reconciliation remains
  authoritative.

### Workstream D: Production-Like Local Deployment

Owns the local dynamic-registry Compose profile, tenant fixtures, secret-manager
seeding, replica orchestration, and failure-injection acceptance harness.

Primary boundaries:

- A dedicated dynamic-registry Compose overlay.
- Local tenant database/schema fixtures.
- Ministack/AWS-compatible secret seeding helpers.
- Replica and failure-injection scripts.
- A dedicated dynamic-registry acceptance command.

Deliverables:

- Two control replicas and two web replicas.
- At least two isolated tenant targets.
- Dynamic provisioning without a static JSON runtime dependency.
- Secret rotation, target change, disable/re-enable, restart, and notification
  outage scenarios.
- Tenant database and secret-manager failure scenarios.

Acceptance criteria:

- Tenants can be provisioned while replicas serve traffic.
- Both replicas converge after create, update, disable, and restart.
- Cross-tenant access is rejected through both replicas.
- A third tenant can be added without editing `.env` or restarting services.
- One tenant database can fail without disabling unrelated tenants.

### Workstream E: Verification, Capacity, and Documentation

Owns production-failure tests, capacity evidence, acceptance reporting, and
operational documentation.

Primary boundaries:

- Focused live registry integration tests.
- A registry-specific staging verifier separate from workflow capacity smoke.
- Registry capacity harness and evidence output.
- Deployment, operational-controls, staging, README, and plan updates.

Deliverables:

- PostgreSQL RLS, event persistence, version, rollback, and cross-tenant tests.
- Registry outage, stale-cache, missed-notification, and restart-recovery tests.
- Multi-replica acceptance evidence with redacted output.
- Capacity runs for 10, 100, and 1,000 synthetic bindings.
- Measurements for lookup latency, cache hit rate, registry load, onboarding
  latency, and propagation latency.
- Documentation that distinguishes local evidence from production claims.

Acceptance criteria:

- Evidence records binding versions, replica identities, provisioning latency,
  convergence outcomes, outage behavior, and capacity parameters.
- Local results do not claim production IAM, network policy, capacity,
  multi-region, or production secret-manager guarantees.

### Dependency Gates

```text
A: Runtime contract and cache
        |
        +--> B: Provisioning and administration
        |
        +--> C: Event convergence and reconciliation
        |        |
        |        +--> D: Production-like local deployment
        |
        +--> E: Unit and PostgreSQL contract tests

B + C
        |
        +--> Application and worker lifecycle integration

B + C + D
        |
        +--> E: Acceptance, capacity, and operational sign-off
```

Execution sequence:

1. Lock Workstream A's event, version, cache, and admin-operation contracts.
2. Run Workstreams B, C, and E's contract tests in parallel against those
   interfaces.
3. Integrate the control API and Temporal worker lifecycle after B and C
   stabilize.
4. Build Workstream D against the integrated provisioning and convergence
   services.
5. Run Workstream E's full acceptance and capacity matrix.
6. Perform one final integration review covering startup, security boundaries,
   RLS, failure semantics, and documentation consistency.

### File Ownership and Coordination

Workstreams must not concurrently edit shared startup wiring, migration files,
or the canonical plan. The following ownership applies unless an integration
gate explicitly transfers it:

- Workstream A owns execution-kernel runtime contracts and cache behavior.
- Workstream B owns provisioning/admin modules and provisioning scripts.
- Workstream C owns convergence lifecycle, notification adapters, reconciliation,
  convergence metrics, and readiness integration.
- Workstream D owns dynamic local Compose overlays, fixtures, and acceptance
  orchestration.
- Workstream E owns verification tests, capacity tooling, evidence, and
  operational documentation.
- Final startup and worker wiring is an integration task after B and C have
  stable contracts.

The static JSON file remains a bootstrap/import format throughout this work. It
must not be used as runtime evidence of dynamic tenant scalability or as a
fallback when the control-plane registry is unavailable.

### Current Implementation Status

The initial runtime slice is implemented:

- durable binding storage and forced-RLS policies are in migration 009;
- runtime lookups use `PostgresTenantBindingRepository`;
- repository-backed cache entries retain binding versions and accept newer
  invalidation events;
- administrative upsert/status operations write durable binding events;
- `scripts/provision-tenant.py` provides validated dry-run, provisioning, and
  disable operations;
- control API and Temporal workers start the shared reconciliation lifecycle;
- reconciliation repairs cache state from durable event history and contributes
  readiness and Prometheus binding-event signals.

The following remain gated behind the next implementation slices:

- PostgreSQL `LISTEN/NOTIFY` or Redis pub/sub low-latency notification;
- connector-role creation and local tenant database/schema provisioning;
- secret-manager existence checks in provisioning before activation;
- multi-replica Compose acceptance harness and failure injection;
- registry-specific capacity harness and production-like evidence bundle.

The implemented reconciliation path is the correctness mechanism while
notification delivery is absent. It is intentionally preferable to adding a
best-effort notification adapter without durable replay, outage handling, and
tests.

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

The `tenant_binding_notify()` trigger (migration 010) publishes binding changes
to the `tenant_binding_changes` channel. `TenantBindingInvalidationSubscriber`
consumes those notifications and invalidates the versioned cache entry
immediately. `TenantBindingReconciler` replays durable `tenant_binding_events`
periodically to recover from missed notifications or restarts.

### Deliverables

- [x] Versioned cache.
- [x] Invalidation subscriber consuming `LISTEN/NOTIFY`.
- [x] Reconciliation loop.
- [x] Cache and propagation-latency metrics.
- [x] Missed-notification tests.
- [x] Restart-recovery tests.
- [x] Stale-cache and disabled-binding tests.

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

- [x] Provision a tenant while replicas serve traffic.
- [x] Query through both control replicas.
- [x] Verify tenant A cannot access tenant B.
- [x] Disable a tenant while requests are active.
- [x] Rotate a tenant database secret.
- [x] Change a tenant target.
- [x] Restart one replica during a binding update.
- [x] Stop notifications and verify reconciliation.
- [x] Stop the secret manager and verify fail-closed behavior for uncached secrets.
- [x] Stop one tenant database and verify unrelated tenants remain available.
- [x] Add a third tenant without changing `.env` or restarting the application.

## 9. Add Failure, Security, and Capacity Tests

Organize tests by production failure mode.

### Unit tests

- [x] Identifier, target, and secret-reference validation.
- [x] Status transitions.
- [x] Version increments.
- [x] Cache hit/miss behavior.
- [ ] Invalidation and duplicate notification handling.
- [x] Unknown tenant/database rejection.

### PostgreSQL integration tests

- [ ] Forced RLS on binding tables.
- [ ] Cross-tenant repository access denied.
- [ ] Runtime and administrative access separation.
- [ ] Optimistic version conflicts.
- [ ] Event persistence.
- [ ] Transaction rollback.

### Secret-manager tests

- [ ] Missing secrets.
- [ ] Malformed secrets.
- [ ] Secret rotation.
- [ ] Secret-manager outage.
- [ ] Unauthorized secret reference.
- [ ] No credential values in errors, logs, or audit payloads.

### Multi-replica tests

- [ ] Both replicas observe a new binding.
- [ ] Both replicas stop using a disabled binding.
- [ ] Both replicas converge after a missed notification.
- [ ] Replica restart loads current state.
- [ ] No replica falls back to stale static JSON.

### Capacity tests

Extend `scripts/capacity_smoke.py` or add a dedicated harness to measure:

- [x] binding lookup latency;
- [x] cache hit rate;
- [ ] registry database load;
- [ ] secret-manager request rate;
- [ ] connection pool utilization;
- [ ] tenant fairness under load;
- [ ] onboarding latency;
- [x] invalidation propagation latency.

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

- [x] `README.md`.
- [x] `docs/deployment.md`.
- [x] `docs/tenant-isolation-inventory.md`.
- [x] `docs/durable-control-plane-repositories.md`.
- [x] `docs/network-egress-allowlist.md`.
- [ ] Security hardening documentation.
- [x] Local staging completion record.
- [ ] Production provisioning and rotation runbook.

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

Status: **Complete**.

Complete multiple tenant databases, two control replicas, dynamic provisioning,
secret rotation, and failure injection.

Exit condition: local staging exercises the intended production runtime path.

## Milestone 6: Verification and Operational Sign-Off

Status: **In Progress**.

Complete security-negative tests, capacity smoke tests, outage tests,
documentation, and deployment/rollback runbooks.

Exit condition: the repository demonstrates dynamic tenant lifecycle behavior,
not only static tenant isolation.

# Definition of Done

- [x] Production runtime does not require `ORQESTRA_TENANT_DATABASES_FILE`.
- [x] Static JSON is documented and implemented as bootstrap/import only.
- [x] Runtime bindings are stored in the control plane.
- [x] Binding metadata contains no credentials.
- [x] Credentials remain in the external secret manager.
- [x] Runtime lookups are tenant-scoped and fail closed.
- [x] Binding tables use forced RLS.
- [x] Binding updates have monotonic versions.
- [x] Multiple replicas converge after binding changes.
- [x] Missed invalidation notifications are repaired by reconciliation.
- [ ] Secret rotation does not require application restart.
- [x] Disabled bindings stop new work.
- [x] Registry outage behavior is tested.
- [x] Tenant database outage does not automatically disable unrelated tenants.
- [x] Local onboarding works without editing `.env`.
- [ ] Local tests use multiple control replicas.
- [x] Cross-tenant negative tests pass.
- [x] Capacity tests measure registry and secret-manager behavior.
- [x] Documentation distinguishes bootstrap configuration from runtime state.
- [ ] `./scripts/verify` and `python3 scripts/ship-check --ci` pass for the completed changes.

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
