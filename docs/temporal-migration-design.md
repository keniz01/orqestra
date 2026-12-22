# Temporal Migration Design

**Status:** Cutover complete in local staging; custom engine deleted
**As of:** 2026-12-12

Temporal has replaced the custom workflow reliability implementation in
local staging (see `docs/security-hardening-wave3-status.md`). The legacy
PostgreSQL tables were dropped by `migrations/002_drop_legacy_workflow_engine.sql`
after export/replay rehearsal. There is no production environment, so
production namespace provisioning and cutover remain future operator
actions, not completed claims.

## Implemented repository contracts

- **Export preflight** (`packages/temporal_workflows/temporal_workflows/export.py`):
  deterministic manifest with per-table row counts and SHA-256 checksums over
  `workflow_leases`, `workflow_idempotency`, `workflow_cancellations`, and
  `workflow_checkpoints`; rows without explicit `org_id` ownership and
  duplicate composite primary keys are rejected.
- **Workflow contracts** (`packages/temporal_workflows/`):
  `temporal_workflow_id` derives `orqestra:<org_id>:<workflow_id>` from the
  existing tenant and workflow identity (separators rejected inside either
  part); `GovernedReadWorkflow` executes steps in order with bounded activity
  retries/timeouts; `execute_step` is keyed by tenant/workflow/step in the
  idempotency store so retries and replays return the recorded outcome
  instead of repeating side effects; cancellation and failure record an
  auditable terminal governance event before the workflow exits;
  `shadow_verify` compares legacy and Temporal step outcomes explicitly for
  the dual-run window. Behavior is proven by time-skipping Temporal tests
  (happy path, lost-response idempotency, transient retry, exhausted-retry
  failure, cancellation terminal state).

## Remaining operator evidence

- Provisioned production Temporal namespace, worker identity, TLS/auth, and
  persistence/backup (wave2-operations action 6). Local staging runs the
  frontend with server-authenticated TLS from a generated local CA
  (`scripts/setup-local-temporal-tls.sh`); mutual TLS is verified locally
  through an nginx gRPC proxy (`docker-compose.wave2-temporal-mtls.yml`,
  `tests/integration/test_temporal_mtls_live.py`, run via
  `scripts/test-temporal-mtls.sh`). Native frontend client-auth is not viable
  with the auto-setup image because its internal clients cannot present
  certificates, so the proxy remains the mTLS boundary. Production auth
  policy and certificate ownership remain operator-owned.
- Dual-run/shadow metrics during the bounded migration window, then caller
  cutover and historical-state verification. Local staging 2026-12-21: the
  governed read workload ran in `shadow` and the comparison matched with no
  differences (`workflow.shadow_verified`); after cutover to `temporal` the
  same goal completed with the identical query hash and row set. A longer
  window and historical-state verification against production remain.

Legacy table and custom-code removal already happened locally
(`migrations/002_drop_legacy_workflow_engine.sql`); what remains is the same
evidence for a production cutover, which does not yet exist because there is
no production environment.

## Ownership split

`governed_orchestrator` no longer coordinates execution. The custom
lease/checkpoint state machine was deleted in Wave 3-E; what remains are the
execution boundary protocol (`GovernedCapabilityExecutor`,
`GovernedReadOutcome`) and the PostgreSQL business/audit/report stores.
`control_api.temporal_service` and `temporal_workflows` own the run loop.

Temporal owns:

- workflow execution history and replay;
- retries, backoff, heartbeats, and timeouts;
- cancellation and recovery;
- idempotency keys and workflow identity;
- durable checkpoints required for replay-safe progress.

PostgreSQL retains only tenant-scoped business records, approvals, report
metadata, provenance, and audit references.

## Migration sequence

1. Export `workflow_leases`, `workflow_idempotency`,
   `workflow_cancellations`, and `workflow_checkpoints`.
2. Reject any row without explicit tenant ownership or valid referential
   integrity; do not infer ownership.
3. Define Temporal workflow IDs from the existing tenant and workflow identity.
4. Run duplicate, retry, timeout, cancellation, recovery, and replay tests.
5. Operate the Temporal workflow and the legacy caller in a bounded migration
   window with one authoritative result path.
6. Switch all production callers to Temporal.
7. Verify retention and audit references, then remove the legacy tables and
   custom reliability code in the same release.

## Required invariants

- A workflow cannot read or write another tenant's state.
- Replays do not repeat external side effects.
- Retries cannot increase policy authority, result bounds, or tenant scope.
- Cancellation is observable and leaves an auditable terminal state.
- Every migration and cutover failure is explicit; no synthetic ownership or
  success-shaped recovery is allowed.

## Exit evidence

- Export manifest with tenant ownership and checksums.
- Referential-integrity and duplicate-key report.
- Passing replay/idempotency/cancellation test report.
- Temporal and legacy-path metrics during the bounded migration window.
- Audit evidence for cutover, rollback, and table removal.
