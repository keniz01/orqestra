# Temporal Migration Design

**Status:** Wave 1 design baseline
**As of:** 2026-12-05

Temporal will replace the custom workflow reliability implementation. The
current PostgreSQL tables remain a bounded migration surface, not a second
long-term workflow engine.

## Ownership split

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
