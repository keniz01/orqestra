# Audit evidence (security-hardening Phase 6)

**Status:** Application boundary complete; production evidence operator-owned
**As of:** 2026-12-21
**Plan:** [`security-hardening-plan.md`](security-hardening-plan.md) Phase 6

The audit boundary must make security-relevant actions attributable,
tamper-evident, and durably retained. A failed audit write for a
security-sensitive operation fails the operation.

## Implemented

| Requirement | Where |
|---|---|
| Per-tenant hash chain (`prev_audit_hash`, `audit_hash`) over canonical payloads | `packages/governed_orchestrator/governed_orchestrator/postgres_store.py` |
| Serialized per-tenant appends (transaction-scoped advisory lock) | same |
| Chain verification and tamper detection | same, covered by `packages/governed_orchestrator/tests/test_postgres_store.py` |
| Append-only trigger and forced RLS on the ledger | `migrations/001_control_plane.sql` |
| Immutable external delivery: S3 Object Lock, COMPLIANCE retention, conditional put, fail-closed | `packages/control_api/control_api/audit.py` |
| Production requires an external WORM bucket | `packages/control_api/control_api/settings.py`, `docker-compose.prod.yml` |
| Database-level evidence with pgaudit | `Dockerfile.postgres`, `docker-compose.yml`, `tests/integration/test_live_postgres.py` |
| Local Object Lock verification (delete, retention shortening, overwrite denied) | `docker-compose.wave2-worm.yml`, verified 2026-12-21 |
| Legal-hold enforcement (held version rejects deletion after retention expiry; deletes after release) | Local RustFS probe, verified 2026-12-21 |

Audited activity includes authentication and session lifecycle, policy
decisions and OPA failures, tenant/database resolution, capability execution,
approvals, workflow lifecycle, memory and embedding jobs, and governance
submission outcomes. Events carry identifiers and redacted payloads only.

## Remaining

- **Operator-owned:** provision the production Object Lock bucket in
  COMPLIANCE mode with retention and legal-hold ownership, and provide the
  endpoint, region, and retention policy (Wave 2 action 5).
- Credential rotation is recorded by `scripts/rotate-connector-secret.py`
  (write, read-back verification, then a redacted `credential.rotated` event);
  the path is drilled against the local secret manager. Invoking it against
  production credentials remains operator-owned. `scripts/record-rotation-evidence.py`
  records evidence for rotations performed by other tools.
- Read-back verification is implemented by
  `scripts/verify-audit-evidence.py` (hash recomputation plus ledger
  cross-check); running it against the production bucket is operator-owned.

## Verification

- `tests/integration/test_live_postgres.py` covers append-only behavior,
  tenant isolation, and pgaudit configuration.
- `packages/governed_orchestrator/tests/test_postgres_store.py` covers chain
  verification and tamper detection.
- The WORM sink was exercised against a real Object Lock store on 2026-12-21
  (see [`security-signoff.md`](security-signoff.md)).
