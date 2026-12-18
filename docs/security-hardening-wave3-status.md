# Security Hardening Wave 3 — Status Report

**As of:** 2026-12-12
**Baseline program:** `docs/archive/security-hardening-wave3-handoff.md`
**Scope note:** there is no production environment for this repository.
"Complete" below means *repository-complete and verified in local staging*
(Compose harnesses with generated credentials). Production provisioning and
cutover were not performed and are not claimed; the operator actions in
`docs/security-hardening-wave2-operations.md` remain the future production
checklist verbatim.

## Workstream outcomes

| Workstream | Status | Evidence |
|---|---|---|
| A. Container hardening | Complete | #135 (prior session): postgres `cap_drop`/`security_opt` + uid-scoped tmpfs, redis non-root, drift guard on every main-compose service. |
| B. Dependency pruning | Complete | #134 (prior session): `pyjwt` removed with import-search proof; parity guard green. |
| C. Type checking | Complete | #136 (prior session): `mypy packages/*/` clean as required CI job. Re-verified this session: 81 files clean. |
| D. Temporal cutover | Complete (local staging) | Backend switch (`ORQESTRA_WORKFLOW_BACKEND=shadow\|temporal`, legacy removed), dedicated-loop `TemporalRuntime`, worker entrypoint (`control_api.worker_main`), result persistence fix (serialized step results through the idempotency store; `PermissionError` → recorded DENIED), shadow adapter with `shadow_verify` metrics + governance events, cancel endpoint, export script (manifest checksum verified live against PostgreSQL) and replay harness (MATCH on synthetic checkpoint). Local Temporal compose boots healthy. |
| E. Custom engine removal | Complete | `migrations/002_drop_legacy_workflow_engine.sql` creates forced-RLS `temporal_step_results`, copies recorded step responses, drops `workflow_leases/idempotency/cancellations/checkpoints`; `workflow_reliability` package, orchestrator state machine, and governed service deleted; bounded replanning moved into `WorkflowBackendService`. Live PostgreSQL suite green on the Temporal path. |
| F. SQLite/in-memory removal (#73) | Complete | New `PostgresApprovalRepository` (`migrations/003_approvals.sql`); every production SQLite/InMemory store deleted across approval_plane, governance, memory_service, task_runtime, semantic_catalog, governed_orchestrator; `check-security-baseline.sh` now bans `import sqlite3` and SQLite/InMemory store definitions repo-wide. Store suites converted to live PostgreSQL tests (69 passing via `scripts/test-live-postgres.sh`); service-logic tests use explicitly marked fakes. Exception #73 closed. |
| G. OWASP ZAP gate | Complete | #137–#142 (prior session), CI dispatch run 48949063959 `success`. |
| H. Catalog ownership → OpenMetadata | Complete (local staging) | Submission client gained bearer-token auth and `submit_table` (PUT `/api/v1/tables` with string-FQN `databaseSchema`, redacted descriptions, audited outcomes); `CatalogOpenMetadataSync` + fail-closed ingestion hook; settings factory composing Presidio tenant boundary; backfill script ensuring OM service/database/schema structure. Overlay gained a one-shot `openmetadata-migrate` service (server depends on its success). Verified live end-to-end: migrate exit 0, server 2.1.1 healthy, backfill synced `orqestra-postgres.orqestra.warehouse.orders` (read-back via API), `governance.submitted` events in PostgreSQL. Presidio verified live (PII redacted, cross-tenant denied). |

## Wave 2 production items (unchanged, deferred)

Wave 2 remains repository-complete with production evidence operator-owned
(`docs/archive/security-hardening-wave2-status.md`). With no production environment,
actions 1–7 in `docs/security-hardening-wave2-operations.md` are future
provisioning work, not blockers for staging completion. The deferred
hardening item (type checking + ZAP) was closed by Wave 3-C/G.

## Findings during Wave 3 close-out (all recorded)

- `activities.execute_step` originally projected away capability values, so
  a Temporal-only path could not produce a report; fixed by persisting the
  serialized result and mapping `PermissionError` to a recorded DENIED
  result (mirrors legacy semantics).
- OpenMetadata overlay defects found by live boot attempts, all fixed:
  (1) default `OPENMETADATA_PIPELINE_VERIFY_SSL=verify-ssl` is not a valid
  OM enum — changed to `no-ssl`; (2) `read_only: true` kills the JVM on its
  GC log path — added `/opt/openmetadata/logs` tmpfs (mode 1777);
  (3) the server image never migrates on boot (`act_ge_property` /
  `openmetadata_settings` missing) — added the `openmetadata-migrate`
  one-shot service (`./bootstrap/openmetadata-ops.sh migrate`, verified
  exit 0); (4) OM 2.1 create payloads use string FQNs (`service`,
  `database`, `databaseSchema`) and reject a plain `password` connection
  field — backfill ensure-step and `submit_table` aligned and verified
  against the live server. Default admin is `admin@open-metadata.org`
  (base64 password via `/api/v1/users/login`).
- Cross-tenant PostgreSQL memory reads raise `MemoryNotFound` (RLS hides
  the row) rather than the in-memory store's authorization error; tests
  updated to the fail-closed PG contract.
- `PostgresCatalogEmbeddingIndex` requires a 1536-dimension provider;
  `HashEmbeddingProvider(dimensions=1536)` used in tests.

## Validation (this session, branch `feat/wave3-staging-completion`)

- `pytest -q`: 225 passed, 59 skipped (live suites skip without DSN)
- `./scripts/test-live-postgres.sh`: 69 passed (control plane, tasks,
  approvals, ledger, memory, catalog, facts, embeddings, reports, RLS)
- `ruff check --select F packages tests`: clean
- `mypy packages/*/`: clean (81 files)
- `./scripts/validate-compose.sh`, `./scripts/validate-wave2-compose.sh`,
  `./scripts/check-security-baseline.sh`, `./scripts/test-opa.sh`: pass
- Local Temporal compose: healthy; export manifest checksum verified
  against live PostgreSQL; replay harness MATCH
- Presidio (local compose): analyze/anonymize round-trip redacts PII;
  cross-tenant redaction denied
- OpenMetadata (local compose): migrate service exit 0; server healthy;
  backfill synced a seeded catalog table and read back via API;
  `governance.submitted` audited in PostgreSQL
- Not verified: production provisioning/cutover (no production
  environment exists)
