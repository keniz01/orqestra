# Durable control-plane repository contracts

**Status:** Living reference
**As of:** 2026-12-18

The control plane exposes repository protocols at each persistence boundary:

- `task_runtime.TaskRepository` stores tenant-owned tasks and requires
  optimistic `expected_version` checks for transitions.
- `approval_plane.ApprovalRepository` stores tenant-scoped approval requests,
  preserves separation of duties, and requires optimistic version checks for
  decisions.
- `governance.GovernanceRepository` (also named `GovernanceLedger` for
  compatibility) appends immutable events idempotently by `event_id` and
  returns only events for the caller's organization.

The durable production adapters are `PostgresTaskRepository` and
`PostgresGovernanceLedger` (`packages/governed_orchestrator/.../postgres_store.py`)
and `PostgresApprovalRepository` (`packages/approval_plane/.../postgres_store.py`).
PostgreSQL stores are the authority for tasks, approvals, and governance
events; no in-memory or SQLite adapter remains in production packages.

`execution_kernel.TenantBindingRepository` resolves active tenant/database
bindings from the durable control-plane registry. The PostgreSQL adapter is
`control_api.PostgresTenantBindingRepository`; `tenant_databases.json` is only
a validated bootstrap input to `scripts/import-tenant-bindings.py`.

Durable adapters may use any storage technology, but must preserve the same
tenant boundary, version conflict behavior, append-only event identity, and
idempotent governance append semantics. Governance event sinks should not
include credentials or unrestricted data results in event payloads.
