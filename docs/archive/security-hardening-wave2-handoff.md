# Security Hardening Wave 2 Handoff

**Status:** Repository workstreams complete; production cutover evidence operator-owned (see `docs/archive/security-hardening-wave2-status.md`)
**As of:** 2026-12-05
**Repository:** `keniz01/orqestra`
**Baseline:** `main` at `d17baf7`

## Wave 1 baseline

Wave 1 is merged and CI-verified through PRs #104-#110. It delivered:

- production OIDC issuer and redirect URL HTTPS validation;
- production audit WORM configuration coverage and fail-closed delivery;
- server-owned connector secret references and explicit egress target policies;
- tenant-isolation inventory and Temporal migration design;
- `pip-audit` CI enforcement and the supported `cryptography` 50.x range;
- updated operational and security-hardening documentation.

The worktree is clean. The required Python, frontend, Compose, OPA,
security-baseline, dependency-audit, and live PostgreSQL checks passed on the
Wave 1 delivery branches.

## Wave 2 objective

Move the remaining security boundaries from contracts and inventories into
production-capable integrations, then remove superseded authority and
workflow-reliability paths only after migration evidence exists.

Wave 2 must preserve these invariants:

- no request or model chooses a tenant, physical target, credential, role, or
  policy;
- PostgreSQL remains the governed source of tenant isolation and read-only
  enforcement;
- connector credentials are resolved only through a server-owned secret
  manager;
- connector network access is explicitly allowlisted and denied by default;
- Temporal owns workflow retries, cancellation, recovery, and idempotency
  before custom workflow tables are removed;
- immutable audit delivery remains fail-closed;
- compatibility code is retained until replacement, backfill, replay, and
  rollback evidence is complete.

The merged Wave 2A application boundaries are documented in
`docs/security-hardening-wave2-operations.md`. MiniStack is used only as an
AWS Secrets Manager-compatible local emulator; production remains AWS Secrets
Manager. Temporal and governance Compose profiles are deployment harnesses,
not proof that the corresponding production systems are provisioned.

## Dependency-ordered workstreams

### Wave 2A: parallel foundations

These workstreams can proceed in parallel from the Wave 1 baseline.

#### A. Database roles and tenant isolation

**Scope**

- define deployment-managed read-only roles and grants;
- rehearse role-based access against every tenant-sensitive table;
- verify missing tenant context, cross-tenant reads/writes, and owner/bypass
  behavior;
- consolidate the tenant resolver and transaction context setup used by
  production repositories.

**Primary references**

- `migrations/001_control_plane.sql`
- `docs/tenant-isolation-inventory.md`
- `tests/integration/test_live_postgres.py`
- PostgreSQL repositories under `packages/**`

**Exit criteria**

- every retained tenant-sensitive table has forced RLS and an acceptance test;
- production roles cannot write through the query path;
- missing or mismatched tenant context fails closed;
- role/grant setup is documented as deployment configuration, not hidden in
  application startup.

#### B. Connector secret-manager and egress adapters

**Scope**

- implement the approved secret-manager adapter behind `SecretResolver`;
- resolve credentials only from binding-owned `SecretReference` values;
- keep secrets out of requests, logs, audit payloads, and connector errors;
- replace exact target-only policy checks with adapter-specific host/port or
  network-policy enforcement;
- add timeout, rotation, unavailable-secret, and denied-egress tests.

**Primary references**

- `packages/connector_execution/connector_execution/security.py`
- `packages/connector_execution/connector_execution/contracts.py`
- `packages/connector_execution/connector_execution/runner.py`
- `packages/connector_execution/connector_execution/postgres.py`

**Exit criteria**

- no production connector accepts inline credentials;
- secret lookup is server-owned, auditable, and fail-closed;
- egress policy is explicit for every production connector;
- connector integration tests prove denied targets never open a connection.

#### C. Security verification gates

**Scope**

- add compatible Bandit, Semgrep, CodeQL, secret scanning, and container
  scanning gates;
- add or retain negative tests for OIDC, sessions, tenant isolation, OPA
  failures, connector boundaries, and immutable audit delivery;
- add OWASP ZAP only against an isolated test deployment with non-production
  credentials.

**Exit criteria**

- each enabled gate has a deterministic CI command and documented scope;
- findings are either fixed or recorded with an owner and expiration;
- no gate weakens production defaults or uploads secrets/artifacts externally.

#### D. Governance and data-lifecycle integrations

**Scope**

- integrate the selected Presidio and OpenMetadata/DataHub boundaries;
- define classification, redaction, retention, and deletion evidence;
- preserve tenant scoping and immutable audit coverage for integration events.

**Exit criteria**

- integration failures are explicit and fail closed for governed operations;
- sensitive values are redacted before external governance submission;
- retention/deletion actions are tenant-scoped and auditable.

### Wave 2B: dependent migrations

Start these only after the relevant Wave 2A exit criteria are met.

#### E. Governed query-pipeline consolidation

Depends on **A** and **B**.

- consolidate duplicate query validation, binding, policy, timeout, and audit
  paths;
- preserve one server-owned tenant/database resolver;
- prove read-only behavior through both application and database boundaries;
- remove duplicate paths only after parity tests pass.

#### F. Temporal workflow migration

Depends on the existing `docs/temporal-migration-design.md`, and on **A** for
ownership/backfill evidence.

- export legacy workflow state with explicit tenant ownership;
- implement Temporal workflow/activity contracts for retry, timeout,
  cancellation, replay, and idempotency;
- dual-run or shadow-verify where safe;
- cut over production callers and verify historical state;
- retain a bounded rollback path until recovery evidence is complete.

**Do not delete** workflow leases, idempotency, cancellation, checkpoints, or
reports until cutover and replay tests pass against the retained historical
dataset.

### Wave 2C: removal and deployment hardening

Depends on **E**, plus the relevant **B**, **C**, and **D** exit criteria.

#### G. Remove superseded paths

- delete custom workflow reliability code and tables after Temporal cutover;
- remove obsolete SQLite/in-memory authority paths from production packaging;
- remove deprecated connector or identity fallbacks;
- update the exception register and security baseline checks.

#### H. Production deployment hardening

- pin and verify deployment images and runtime dependencies;
- move all required secrets to approved secret-file or secret-manager paths;
- enforce production OIDC, Redis, OPA, PostgreSQL, WORM, connector egress, and
  embedding prerequisites at startup;
- document rollback, rotation, incident response, and evidence retention.

## Delivery rules

Use one branch per coherent change. Keep commits small, push only through a
pull request, run focused tests before opening the PR, and merge only after
all required CI checks pass. Do not combine migration/removal changes with
their prerequisite implementation unless the replacement and rollback
evidence are in the same reviewed unit.

## Validation checklist

```bash
./.venv/bin/pytest -q
./.venv/bin/ruff check --select F packages tests
./.venv/bin/pip-audit --skip-editable
./scripts/validate-compose.sh
./scripts/check-security-baseline.sh
./scripts/test-opa.sh
./scripts/test-live-postgres.sh
git diff --check
git status --short --branch
```

## Handoff risks

- Deployment-managed PostgreSQL roles may differ between local Compose and
  production; acceptance tests must not assume application ownership.
- Secret-manager and network-policy APIs are external trust boundaries and
  require explicit failure, timeout, rotation, and audit behavior.
- Temporal cutover can duplicate or lose work if idempotency keys and historical
  ownership are not verified before switching callers.
- Security scanners may expose existing findings; do not suppress findings
  without a scoped, expiring exception and compensating control.

## Wave 2 definition of done

Wave 2 is complete when production connector secrets and egress are enforced,
dedicated database roles and tenant isolation are acceptance-tested, the
governed query path is consolidated, Temporal owns workflow reliability,
governance integrations are tenant-safe and auditable, required CI gates are
active, and all retired paths have removal evidence.
