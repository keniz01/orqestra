# Product Requirements — Current Follow-up

**Status:** Implementation backlog reconciled against source and tests
**As of:** 2026-12-23
**Inputs:** repository source, focused tests, full Python suite, frontend
typecheck/build, and current Git history

This document supersedes the 2026-12-18 stock-take. The implementation and
tests are authoritative for repository status; staging and production claims
are listed separately and are not inferred from documentation alone.

## 0. Evidence snapshot

The current checkout was verified with:

- `python -m pytest -q`: **477 passed, 85 skipped**;
- `apps/experience-web`: `npm run lint` and `npm run build`: **passed**;
- `scripts/check-docs.sh`: **passed**.

The following repository-owned slices are present in source and covered by
tests:

- goal-driven catalog planning and server-owned source/database resolution:
  `packages/read_workflows/read_workflows/catalog_reads.py`,
  `packages/control_api/control_api/server.py`;
- seeded tenant catalog and memory fixtures:
  `scripts/seed_fixture_tenant.py`,
  `tests/integration/test_fixture_tenant.py`;
- evidence critique and bounded narrowing replanning:
  `packages/read_workflows/read_workflows/critic.py`,
  `packages/read_workflows/read_workflows/replanner.py`,
  `packages/control_api/tests/test_temporal_backend.py`;
- the four experience-web UX fixes:
  `apps/experience-web/src/App.tsx`,
  `apps/experience-web/src/styles.css`;
- SCIM user provisioning, approval inbox/JIT flow, PostgreSQL and HTTP JSON
  connector adapters, MCP, audit export, schedules, and operational metrics.

## 0. Verified baseline (works today)

Staging (Docker on the MacBook, Keycloak harness, Temporal, MiniStack):

| Capability | Evidence |
|---|---|
| OIDC login (Keycloak) → Redis-backed opaque session | browser login, `/api/workflows` 200 |
| CSRF-protected goal submission from the SPA | POST accepted |
| Temporal workflow execution (server + worker) | `workflow.temporal.completed` |
| Deny-by-default OPA policy decision | `kernel.capability_decision allow`, tenant-bound input |
| Tenant-scoped read against tenant DB via Secrets Manager | `kernel.capability_executed allow` |
| Evidence-backed report + audit ledger + trace history | UI report, governance events |

The governed read path and its repository-owned planning, context, critique,
replanning, connector-policy, multi-connector, and per-tenant execution-quota
components are implemented. What remains is live-environment acceptance,
external integrations, and production operations.

## 1. UX requirements — **IMPLEMENTED**

| ID | Requirement | Acceptance criteria | Prio |
|---|---|---|---|
| UX-1 | Evidence sections stack vertically so long citations/hashes render on one line | Implemented in `styles.css`; frontend build passes | P0 |
| UX-2 | Every workflow state has a distinct status chip | Implemented in `styles.css`; frontend build passes | P0 |
| UX-3 | Result metric values never overflow their card | Implemented in `styles.css`; frontend build passes | P1 |
| UX-4 | Review outcome renders no stray blank line | Implemented in `App.tsx`; frontend build passes | P2 |

## 2. Product functionality requirements

### A. Make the experience real

| ID | Requirement | Notes / acceptance | Prio |
|---|---|---|---|
| F-1 | Replace the staging probe with goal-driven capability adapters | **Implemented:** catalog metadata is scored into a bounded typed read plan and executed through the governed connector path; covered by read-workflow/control tests | P0 |
| F-2 | Seed tenant catalog + memory so context assembly is non-trivial | **Implemented:** fixture seeding is idempotent and tenant-isolated; integration coverage verifies policy-filtered catalog and memory context | P0 |
| F-3 | Wire critic/replanner into production | **Implemented:** `WorkflowBackendService` uses `EvidenceCritic` and bounded `NarrowingReadWorkflowReplanner`; backend tests cover completion and bounded retry behavior | P0 |
| F-4 | Exercise the embedding-worker path | Repository implementation and live-test coverage exist; rerun requires Docker/Ollama and is not asserted by the ordinary suite | P1 |
| F-5 | Test a real model provider | Provider implementations and eval coverage exist; live acceptance remains endpoint/configuration-dependent | P1 |

### B. Governance and integration depth

| ID | Requirement | Notes | Prio |
|---|---|---|---|
| F-6 | Per-connector OPA action policies | **Implemented in repository:** connector identity and action are included in OPA requests and policy tests | P1 |
| F-7 | Additional connector families beyond PostgreSQL | **Repository slice implemented:** HTTP JSON connector is registered and the governed control-service workflow path has regression coverage alongside PostgreSQL | P1 |
| F-8 | Approval inbox UX + JIT approval flow | **Implemented in repository:** approval API, web inbox, and park/resume flow are present and tested | P1 |
| F-9 | Agent identity / delegated capability tokens + MCP surface | **Implemented in repository:** tenant agent registry, signed delegation tokens, and HTTP MCP endpoint are present and tested | P2 |
| F-10 | Audit UI/export and operational dashboards | **Implemented in repository:** audit export, Prometheus metrics, alert rules, and dashboard are present | P2 |
| F-11 | Capacity validation and backup/restore drills | Scripts and test coverage exist; live execution remains environment-dependent | P2 |

### C. Security-plan phases still open

| ID | Requirement | Prio |
|---|---|---|
| F-12 | Phase 3: forced RLS on all remaining tenant-sensitive tables; dedicated read-only roles applied | Repository guards, migrations, and role scripts exist; live PostgreSQL verification is environment-dependent | P1 |
| F-13 | Phase 4: consolidate to one governed query pipeline | **Implemented in repository:** production entries share `connector_execution.execute_read_only_statement`; parity tests exist | P1 |
| F-14 | Phases 7–8: production Presidio/OpenMetadata integration; production secret-manager client and adapter-specific network enforcement | Repository boundaries and local harnesses exist; production endpoints and enforcement remain operator-owned | P1 |
| F-15 | Phase 9: final sweep of unused policy/masking/audit modules | **Implemented in repository:** dead-module guard and CI checks exist | P2 |

### D. Operator-only (blocked on infrastructure, not code)

| ID | Item |
|---|---|
| F-16 | Keycloak/Authentik production IdP | Local staging 2026-12-22: two independent realms/issuers (`orqestra`→org-1, `orqestra-b`→org-2) with per-tenant clients, users, tenant/role claims, and signing-key rotation; federation tests verify each tenant against its own issuer and reject cross-issuer and mismatched-tenant tokens; production IdP deployment remains operator-owned |
| F-17 | AWS Secrets Manager real entries + rotation | Local staging 2026-12-21: `connectors/org-1/default` created in MiniStack with least-privilege reader; rotation evidence still emulated |
| F-18 | Per-tenant database roles | Local staging 2026-12-21: roles provisioned; read allowed, write denied, RLS bypass denied, missing context returns no rows |
| F-19 | Network egress policy | Allowlist documented in `docs/network-egress-allowlist.md`; `scripts/verify-egress-host.sh` renders and offline-validates the nftables ruleset and can apply/probe on a Linux host; enforcement evidence remains operator-owned |
| F-20 | WORM/Object Lock bucket | Local staging 2026-12-21: `docker-compose.wave2-worm.yml` (RustFS) enforces COMPLIANCE retention; delete, retention shortening, and overwrite denied; production bucket remains operator-owned; legal-hold administration enforces tenant prefix, admin roles, and audit, with live delete/shorten/deny tests (`scripts/verify-archive.sh`) |
| F-21 | Temporal production namespace/TLS/backup + dual-run window + cutover | Local staging 2026-12-21: server-authenticated TLS verified end-to-end (correct CA connects; plaintext, system trust store, and CA-without-TLS rejected), and the backup/restore drill matches row counts; the bounded dual-run window matched with no differences and the cutover to `temporal` reproduced the same query hash and rows; mutual TLS is verified through the nginx gRPC proxy (`scripts/test-temporal-mtls.sh`: no-cert rejected, valid/rotated accepted, expired and untrusted-CA rejected), native frontend client-auth is not viable with auto-setup, and production auth policy remains operator-owned |
| F-22 | Presidio/OpenMetadata production endpoints | Local staging 2026-12-21: live Presidio redaction verified (anonymizer payload fixed to the documented top-level `new_value`), cross-tenant denied; OpenMetadata overlay verified earlier |
| F-23 | Authenticated ZAP scan | Local staging 2026-12-21: `run-zap-baseline.sh` supports session injection; scan verified the session (HTTP 200) and crawled authenticated API routes; 0 failures/warnings |
| F-24 | Formal security sign-off | Packet ready for signature in `docs/security-signoff.md` |

## 3. Operator-owned work boundary

The following eight tasks require production infrastructure access, an
operator-owned account, or an accountable approval. They are not repository
implementation tasks and should not be marked complete from source or unit
tests alone.

| # | Operator task | Repository reference |
|---:|---|---|
| 1 | Provision and operate the production IdP and tenant federation | F-16; `docs/security-hardening-wave2-operations.md` |
| 2 | Create and rotate real AWS Secrets Manager connector entries | F-17; `docs/security-hardening-wave2-operations.md` |
| 3 | Enforce production host/network egress policy | F-19; `docs/network-egress-allowlist.md` |
| 4 | Provision production Object Lock/WORM storage and legal-hold ownership | F-20; `docs/ARCHIVE_AND_LEGAL_HOLD.md` |
| 5 | Configure the production Temporal namespace, TLS, backups, and cutover | F-21; `docs/temporal-migration-design.md` |
| 6 | Deploy and operate production Presidio/OpenMetadata endpoints | F-22; `docs/phase7-data-governance.md` |
| 7 | Run production-like capacity/recovery evidence where infrastructure access is required | F-11; `docs/security-hardening-wave2-operations.md` |
| 8 | Complete formal security sign-off and approve launch | F-24; `docs/security-signoff.md` |

Local staging evidence can reduce risk for these tasks, but does not transfer
production ownership or constitute formal acceptance.

### E. Documentation

| ID | Requirement | Prio |
|---|---|---|
| F-25 | Missing phase docs (roadmap 5–6, hardening-plan phase 6) | Done: `phase5-product-experience.md`, `phase6-enterprise-maturity.md`, `phase6-audit-evidence.md` | P2 |

| F-26 | Per-tenant execution quota | **Implemented in repository:** production control-service execution uses a bounded Redis-backed tenant-keyed lease quota with atomic acquire/release and fail-closed error handling; the process-local quota remains the default for single-process tests. Operations must set the lease TTL above the maximum execution duration because long-running executions can outlive their lease, and release failure can surface a successful execution as failed | P1 |

## 4. Out of scope

- Writes/transformations (roadmap Phase 7).
- VPS / Kubernetes / remote deployment (ADR: staging-only Docker; see
  `docs/architecture-decision-record.md`).

## 5. Current next actions

1. Run the live Docker/Ollama, recovery, capacity, and production-like
   integration checks in an environment that provides those dependencies.
2. Obtain formal security sign-off and complete operator-owned production
   provisioning; do not mark those as repository implementation tasks.
