# Orqestra Security Hardening and Dead-Code Removal Plan

**Status:** Plan of record
**As of:** 2026-12-18

## Mission

Orqestra is a security and governance gateway first. Orchestration, AI,
catalog, and user-experience features are subordinate to authenticated,
tenant-scoped, policy-approved, read-only data access.

The canonical security baseline is:

`/Users/keniz01/Documents/repos/secure-db-access-gateway`

This plan is intentionally ruthless: deprecated security paths, compatibility
fallbacks, duplicate policy engines, and dead deployment modes are removal
targets, not long-term migration surfaces.

## End state

```text
Client
  -> Keycloak or Authentik (OIDC, MFA, roles, lifecycle)
  -> Authlib + Redis session gateway (opaque browser sessions, CSRF)
  -> Orqestra security gateway
       -> server-owned tenant/database binding
       -> OPA/Rego authorization
       -> PostgreSQL RLS and dedicated read-only role
       -> Temporal workflows
       -> immutable audit pipeline
```

The following are prohibited in production:

- Custom JWT/JWKS validation in application request code.
- Retired provider-specific runtime code after the OIDC migration.
- In-process or allow-all policy evaluators.
- OPA-disabled authorization fallbacks.
- Browser-visible access tokens.
- In-memory sessions, SQLite authority stores, or process-local security state.
- Request-supplied connection strings, credentials, hosts, roles, or tenants.
- Application-only tenant isolation.
- Write-capable credentials in the query path.
- Silent audit sinks or best-effort security-event persistence.
- Custom workflow leases, retries, recovery, or cancellation after Temporal migration.
- LLM authority over tenants, credentials, policy, or execution.

## Current status — 2026-12-18

The repository is clean on `main`; see
`docs/security-hardening-wave3-status.md` for the latest verified session
evidence (225 pytest passing, live PostgreSQL suite green, Wave 3
workstreams A–H complete in local staging). Merged milestones:

- Phase 0 baseline and fail-closed dependency gates.
- Phase 1 Authlib OIDC and Redis-backed opaque sessions. The self-hosted OIDC
  provider remains an operator-managed deployment prerequisite.
- Phase 2 OPA-only production authorization; the in-process evaluator and
  production policy fallback are removed.
- The Phase 3 workflow/report tenant-isolation slice, including forced RLS,
  server-owned tenant context, and fail-closed handling of legacy unowned
  workflow rows.
- Phase 5 custom workflow engine removal: Temporal owns workflow reliability;
  legacy tables and code dropped by `migrations/002_drop_legacy_workflow_engine.sql`
  after export/replay rehearsal (local staging cutover complete).
- Phase 6 PostgreSQL plus immutable external audit evidence, hash-chain
  verification, and `pgaudit`.
- The Phase 7 memory and semantic-catalog scope-boundary slice.
- The Phase 8 bounded AI and connector-authority slice, including explicit
  server-owned secret references and connector egress target allowlists.
- Wave 3 SQLite/in-memory removal (#73), dependency pruning, container
  hardening, type checking, and the OWASP ZAP gate.

Phases 3, 7, and 8 are not fully complete as roadmap phases. Their remaining
deployment and integration work is listed below. Phase 4 is audited with
the tenant execution quota implemented at the application boundary;
Phase 9 is complete (Wave 3 A/B/E/F plus the 2026-12-22 dead-module sweep
and CI guard).

## Verified status notes

The workflow report tenant-isolation change:

- `workflow_reports` now has `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL
  SECURITY`.
- The tenant policy uses transaction-local `app.org_id`.
- PostgreSQL report reads and writes set `app.org_id` before accessing the
  table.
- Live integration coverage verifies report persistence and tenant scoping.

The former workflow reliability tables (`workflow_leases`,
`workflow_idempotency`, `workflow_cancellations`, `workflow_checkpoints`)
were dropped by `migrations/002_drop_legacy_workflow_engine.sql` after
export/replay rehearsal; step results persist in forced-RLS
`temporal_step_results`.

## Current removal inventory

### Delete after replacement is live

| Current path | Removal target |
|---|---|
| `packages/governed_orchestrator/governed_orchestrator/orchestrator.py` | ~~Custom leases, retries, recovery, checkpoints, and cancellation~~ Done: only retained outcome contracts remain; workflow reliability is Temporal-owned (Wave 3-E). |
| `packages/governed_orchestrator/governed_orchestrator/postgres_store.py` | ~~Workflow reliability tables and state-machine code~~ Done: only tenant-scoped business/audit repositories remain (Wave 3-E). |
| `workflow_leases`, `workflow_idempotency`, `workflow_cancellations`, `workflow_checkpoints` in `migrations/001_control_plane.sql` | ~~Remove after Temporal migration and data export/retention verification~~ Done by `migrations/002_drop_legacy_workflow_engine.sql`. |
| Any SQLite or in-memory production adapter | ~~Delete; retain only explicitly marked unit-test fixtures~~ Done in Wave 3-F; exception #73 closed. |
| `packages/control_api/control_api/server.py` (`_immutable_audit_sink`) | Retain only as a mandatory fail-closed sink; add immutable external delivery and remove any future no-op or best-effort fallback. |
| Operator-managed self-hosted OIDC provider | Deploy and operate Keycloak or Authentik; this repository wires the Authlib client and session boundary but does not provision the identity service. |

### Refactor, do not delete

| Current path | Required outcome |
|---|---|
| `packages/execution_kernel/execution_kernel/engine.py` | Reduce to a thin governed execution coordinator. Remove embedded identity, tenant, policy, approval, and audit implementations. |
| `packages/memory_service/memory_service/models.py` | Retain domain models only; move scope enforcement to PostgreSQL RLS and OPA. |
| `packages/read_workflows/read_workflows/planner.py` | Retain typed plan validation and bounded context; remove any implicit execution authority. |
| `packages/connector_execution/connector_execution/contracts.py` | Retain connector contracts; require secret-manager credentials and OPA authorization. |
| `packages/semantic_catalog/` | Retain adapters only; move catalog/provenance ownership to OpenMetadata or DataHub. |

## Phase 0: establish the deletion baseline — **COMPLETE**

1. Freeze new custom security, authorization, masking, lease, and audit code.
2. Record every runtime import and deployment reference to the removal inventory.
3. Add CI checks that fail if production imports `RulePolicyEvaluator`, custom
   JWT validation from `packages/control_api/control_api/oidc.py`, in-memory
   sessions, SQLite authority stores, or a no-op/best-effort audit sink.
4. Make production startup fail closed when OPA, Redis, tenant configuration,
   read-only database enforcement, or audit storage is unavailable.
5. Add a security exception register with owner, reason, expiry, and removal
   issue. Exceptions are not compatibility guarantees.

The active register is maintained in
`docs/security-exception-register.md`; every new exception requires a dated
entry before the associated compatibility path is merged.
The corresponding runtime and deployment inventory is maintained in
`docs/security-baseline-inventory.md`.

## Phase 1: replace authentication and sessions — **APPLICATION BOUNDARY COMPLETE**

Deploy Keycloak or Authentik as the self-hosted OIDC provider. Use Authlib for
the authorization-code flow and OIDC discovery.

Implement the reference pattern from:

- `secure-db-access-gateway/auth0_api/app/auth/oauth.py`
- `secure-db-access-gateway/auth0_api/app/auth/session_store.py`
- `secure-db-access-gateway/auth0_api/app/security/csrf.py`
- `secure-db-access-gateway/auth0_api/app/middleware/setup.py`

Requirements:

- Redis-backed opaque sessions with TTL.
- Access tokens stored server-side only.
- Session rotation after login.
- Revocation on logout and account disablement.
- SameSite, Secure, HttpOnly, and production `__Host-` cookies.
- Origin/Referer, Fetch Metadata, request-marker, and double-submit CSRF
  defenses.
- No browser access token response.
- No in-memory production session fallback.

`packages/control_api/control_api/oidc.py` and its production consumers have
been removed. The remaining exception is operational: a self-hosted OIDC
provider must be deployed and managed outside this repository.

## Phase 2: make OPA the only authorization engine — **COMPLETE**

Deploy a pinned and scanned OPA image using the reference topology:

- `secure-db-access-gateway/docker-compose.yml`
- `secure-db-access-gateway/docker-compose.prod.yml`
- `secure-db-access-gateway/sql_query_api/services/opa_policy_engine.py`
- `secure-db-access-gateway/sql_query_api/opa/policies/gateway.rego`

Implement:

- Deny-by-default Rego policies.
- Deny precedence.
- Role hierarchy and separation of duties.
- Tenant, database, table, column, row, connector, workflow, and memory
  decisions.
- Strict OPA request/response schemas.
- Fail-closed timeout, transport, malformed-response, and missing-result paths.
- `opa fmt`, `opa check`, `opa test`, and bundle-build CI gates.
- Signed or integrity-checked policy bundles.

The production cutover is complete. The following legacy paths are removed or
blocked:

- `RulePolicyEvaluator`.
- Duplicate policy constants and role logic.
- Production `OPA_ENABLED=false` behavior.
- Any allow-all or success-shaped policy fallback.

## Phase 3: enforce tenant isolation below the application — **REPOSITORY-COMPLETE (production tenant roles operator-owned)**

`workflow_reports` now satisfies the tenant-ownership and forced-RLS
requirement, and the former workflow reliability tables were dropped at
Temporal cutover (migration 002). Every retained security-sensitive table is
inventoried with forced RLS; `tests/integration/test_live_postgres.py` fails
when the deployed schema and the inventory diverge or when the deployment role
script misses an inventoried table. The server-owned resolver contract and
the single governed query pipeline are covered by Phase 4. Production tenant
database roles remain operator-owned (wave2 action 3).

Adopt the server-owned resolver pattern from:

`secure-db-access-gateway/sql_query_api/services/tenant_database_resolver.py`

Rules:

- Clients submit opaque logical database IDs only.
- Physical endpoints, schemas, credentials, and roles are server-owned.
- Missing, duplicate, or ambiguous mappings fail startup.
- Unknown tenant/database combinations deny access.
- Tenant context is transaction-scoped and derived from the authenticated
  principal, never trusted from arbitrary request fields.

Require the reference read-only controls from:

`secure-db-access-gateway/sql_query_api/repositories/sql_query_repository.py`

Delete any production fallback that permits unscoped database access.

## Phase 4: replace the custom query security boundary — **COMPLETE (single session core)**

Reduce `packages/execution_kernel/execution_kernel/engine.py` to one thin
orchestration layer around a single governed pipeline:

1. Authenticate.
2. Resolve principal and tenant.
3. Resolve server-owned database binding.
4. Enforce tenant quota and concurrency.
5. Validate SQL AST and statement type.
6. Ask OPA for authorization.
7. Apply row restrictions.
8. Rewrite masked columns.
9. Execute with PostgreSQL RLS and a read-only role.
10. Apply post-execution masking.
11. Enforce timeout, row, and byte limits.
12. Audit success and every security-relevant failure.

Model the pipeline on:

`secure-db-access-gateway/sql_query_api/services/query_gateway.py`

Delete duplicate SQL checks, authorization checks, tenant checks, and masking
paths once the single pipeline is authoritative.

### Phase 4 audit (2026-12-22)

Both production entries run the same read-only core
(`connector_execution.execute_read_only_statement`), verified by
`tests/integration/test_query_pipeline_parity.py` (8 passing). SQL validation
exists only in `execution_kernel/sql.py`, masking is applied once in the
kernel after execution, and connector bounds cover timeouts, rows, and bytes.
No duplicate SQL, authorization, tenant, or masking path remains.

The production control service now uses an atomic Redis-backed, tenant-keyed
execution lease quota with bounded expiry and fail-closed Redis error handling.
The process-local quota remains available for single-process tests; shared
Redis availability and capacity remain deployment concerns. The configured
lease TTL must exceed the maximum execution duration because a long-running
execution can outlive its lease, and a release failure can turn an otherwise
successful execution into a failed request.

## Phase 5: remove the custom workflow engine — **COMPLETE (local staging)**

Temporal is deployed for durable workflow execution. Leases, retries,
heartbeats, timeouts, cancellation, recovery, replay-safe execution, and
workflow idempotency are Temporal-owned; see
`docs/temporal-migration-design.md`.

The old workflow tables and code were deleted after export, ownership
verification, and replay rehearsal (`migrations/002_drop_legacy_workflow_engine.sql`).
Production namespace provisioning, dual-run metrics, and caller cutover
remain operator actions (wave2 action 6); there is no production
environment yet.

No long-term dual workflow engine is permitted.

## Phase 6: make audit evidence mandatory — **APPLICATION BOUNDARY COMPLETE**

The production path sends governance events to the PostgreSQL ledger and the
configured S3 Object Lock evidence boundary. The application requires the
external bucket in production; delivery failures raise and fail the governed
operation rather than becoming a success-shaped fallback. PostgreSQL is also
built with `pgaudit` enabled for database-level evidence.

Audit:

- Authentication and session lifecycle.
- Policy decisions and OPA failures.
- Tenant/database resolution.
- SQL validation and execution.
- Masking decisions.
- Approvals and separation-of-duties checks.
- Workflow lifecycle and administrative actions.
- Memory and connector access.
- Credential rotation.

Adopt the reference chain pattern:

- `audit_hash`
- `prev_audit_hash`
- Canonical payload serialization.
- Chain verification.
- Tamper-detection tests.

Reference:

- `secure-db-access-gateway/sql_query_api/config/app_logger.py`
- `secure-db-access-gateway/sql_query_api/tests/test_audit_hash_chain.py`

Ship high-value events to append-only WORM object storage with COMPLIANCE
retention and immutable object keys. A failed audit write must fail closed for
security-sensitive operations; it must not be silently logged and ignored.

## Phase 7: remove unsafe data-governance assumptions — **REPOSITORY SLICE COMPLETE**

For `packages/memory_service/memory_service/models.py`:

- Enforce `scope_id` through PostgreSQL RLS.
- Require tenant and scope context on every operation.
- Deny unknown or stale classification.
- Add retention and deletion enforcement.
- Audit all sensitive reads and exports.
- Prevent cross-tenant embeddings and retrieval.

Use:

- Microsoft Presidio for PII discovery and redaction.
- OpenMetadata or DataHub for catalog, ownership, lineage, and freshness.
- OPA for access decisions.

Delete exact-column-only masking as the primary control. It may remain only as
defense in depth after policy and query rewriting.

## Phase 8: constrain AI and connector authority — **IMPLEMENTATION SLICE COMPLETE**

Retain the typed contracts in:

- `packages/read_workflows/read_workflows/planner.py`
- `packages/connector_execution/connector_execution/contracts.py`

Remove any path allowing an LLM or connector request to choose:

- Tenant.
- Physical database.
- Credentials.
- Policy.
- Role.
- Approval outcome.
- Unbounded query or result size.

Require bounded context, strict schemas, allowlisted tools, timeouts,
cancellation, secret-manager credentials, network destination allowlists, and
OPA authorization for every connector action.

Presentation-only LLM failures may fall back to a safe table. Authorization and
data-boundary failures may not fall back permissively.

### Phase 8 implementation slice

The current connector and planning boundaries now enforce server-side bounds on
statements, parameters, plan goals, plan arguments, result rows/bytes, provider
responses, and execution timeouts. Connector implementations must identify as
the server-owned connector selected by the logical database binding; mismatches
fail closed before connector work starts. Bindings now also require a
server-owned secret reference and an explicit egress target allowlist, with
runner enforcement before connector work begins. Model plans remain typed and
capability-allowlisted, and provider responses remain size-bounded.

Remaining blockers are deliberate: the repository defines the secret-manager
resolution and egress-policy contracts, but does not yet provide a production
secret-manager client or adapter-specific network enforcement. Physical
destinations remain server-owned configuration rather than being invented here.
OPA authorization covers the connector capability boundary, including
per-connector action policies. Production secret-manager/network integration
remains required before Phase 8 can be considered complete.

## Phase 9: delete deployment and dependency dead weight — **COMPLETE**

Wave 3 closed dependency pruning (#134), container hardening (#135), the
SQLite/in-memory adapters (#73), and the old workflow persistence deps
(Wave 3-E). The final sweep of unused policy, masking, and audit modules
found none: the import graph and vulture report no dead modules or symbols,
and `scripts/check-dead-modules.py` now guards against regressions in CI.
`docker-compose*.yml` and `pyproject.toml` were reviewed: every remaining
service and dependency has a live consumer. The retired-path checklist:

- Retired identity runtime packages and settings.
- Deprecated inline policy dependencies.
- In-memory/session compatibility packages.
- SQLite production adapters.
- Old workflow persistence dependencies.
- Unused policy, masking, or audit modules.

Deployment requirements:

- Internal-only OPA, Redis, Temporal, and database services.
- No unnecessary published ports.
- Read-only filesystems.
- Dropped capabilities.
- Non-root containers.
- `no-new-privileges`.
- Pinned and scanned images.
- Explicit secret loading.
- Restricted egress.
- Separate development-only overrides.

## CI and release gates

Required checks before production deployment:

- OPA format, check, test, and bundle verification.
- Python tests, lint, and type checking.
- Bandit.
- pip-audit (enabled in the Python CI job; the supported cryptography range is
  pinned to a vulnerability-free release line).
- Semgrep.
- CodeQL.
- Secret scanning.
- Container scanning.
- OWASP ZAP.
- PostgreSQL RLS integration tests.
- Cross-tenant negative tests.
- Session and CSRF tests.
- OPA outage and malformed-response tests.
- Read-only database tests.
- Audit-chain tamper tests.
- Workflow replay/idempotency tests.
- PII leakage tests.
- Connector credential-boundary tests.
- Documentation link and index-reachability checks (`./scripts/check-docs.sh`).

CI must fail if any deleted or deprecated path is imported by production code.

## Release sequence

### Release 1: close immediate bypasses

- Verify that no no-op or best-effort audit sink is reachable and make the
  current durable audit callback fail closed on persistence errors.
- Disable production inline policy fallback.
- Fail closed on missing OPA, tenant configuration, Redis, and read-only role.
- Add cross-tenant and missing-context negative tests.
- Freeze new custom security code.

### Release 2: identity and policy cutover

- Authlib and Redis sessions are wired.
- OPA and the Rego bundle are deployed.
- Custom JWT validation and `RulePolicyEvaluator` are removed.
- Deploy and operate Keycloak or Authentik before treating the release as
  operationally complete.

### Release 3: database isolation

- Keep the completed `workflow_reports` RLS changes; workflow reliability
  tables were removed during the Temporal cutover (migration 002).
- Add server-owned tenant/database resolver.
- Enforce dedicated read-only roles.
- Consolidate the governed query pipeline.

### Release 4: workflow and audit replacement

- Migrate workflow execution to Temporal. (Done in local staging.)
- Complete audit coverage and hash chaining.
- Move high-value audit events to immutable storage.
- Delete custom lease/checkpoint/recovery code and tables. (Done, Wave 3-E.)

### Release 5: governance and operational hardening

- Integrate Presidio and OpenMetadata/DataHub.
- Harden connectors and LLM boundaries.
- Remove unused dependencies and deployment services.
- Enforce the full CI/security gate set.

## Definition of done

Orqestra is not security-first until all of the following are true:

- OIDC and server-side sessions are the only production identity path.
- OPA/Rego is the only production authorization path.
- PostgreSQL RLS enforces tenant isolation.
- Production data access is read-only at the database boundary.
- Temporal owns workflow reliability.
- Audit events cannot be discarded and are tamper-evident.
- Memory, connectors, SQL, and AI calls are tenant-scoped and policy-authorized.
- No deprecated or dead security code remains reachable from production.
- No undocumented compatibility fallback remains enabled.
- Negative security tests pass in CI.
- The reference repository’s security invariants are enforced as automated
  repository policy.
