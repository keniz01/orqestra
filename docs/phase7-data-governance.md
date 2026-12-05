# Phase 7 data-governance hardening

This increment closes the memory scope boundary without inventing external
governance deployments:

- Memory reads and vector retrieval require an explicit `scope_id`.
- PostgreSQL binds both `org_id` and `scope_id` to transaction-local context.
- Memory records reject invalid scope/owner relationships and PostgreSQL rejects
  unknown classifications or retention policies.
- Catalog classification columns are constrained to the declared enum range.
- Expired memory remains unreadable through every store adapter.

## Remaining blockers

- Presidio is not a repository dependency or service contract; PII discovery
  and redaction remain a deployment/integration task.
- OpenMetadata/DataHub is not a repository dependency or service contract;
  catalog ownership, lineage, and freshness remain adapter integration work.
- Memory read/export audit events are not yet wired to the mandatory external
  evidence sink from Phase 6.
- Existing PostgreSQL rows with non-canonical memory scope IDs must be migrated
  or rejected before the new database constraint can be applied.

These are explicit integration blockers, not permissive fallbacks.
