# Phase 7 data-governance hardening

**Status:** Repository slice complete
**As of:** 2026-12-18

This increment closes the repository-owned memory and catalog scope boundary
without inventing external governance deployments:

- Memory reads and vector retrieval require an explicit `scope_id`.
- PostgreSQL binds both `org_id` and `scope_id` to transaction-local context.
- Memory records reject invalid scope/owner relationships and PostgreSQL rejects
  unknown classifications or retention policies.
- Catalog classification columns are constrained to the declared enum range.
- Expired memory remains unreadable through every store adapter.

The repository slice is merged and covered by the PostgreSQL and contract test
suite. It is not a claim that the external governance services are deployed.

## Remaining blockers

- Presidio is an external service contract: the repository supplies the
  tenant-scoped, fail-closed redaction boundary
  (`memory_service.redaction`), but the live analyzer/anonymizer deployment
  remains an operator integration task.
- OpenMetadata/DataHub is an external service contract: the repository
  supplies the redact-before-send submission boundary
  (`governance.submission`) with audited, fail-closed behavior, but catalog
  ownership, lineage, and freshness in a provisioned OpenMetadata deployment
  remain operator verification work.
- Memory retention and deletion are tenant-scoped and auditable through
  `MemoryLifecycleService`; memory read/export audit events are not yet wired
  to the mandatory external evidence sink from Phase 6.
- Existing PostgreSQL rows with non-canonical memory scope IDs must be migrated
  or rejected before the new database constraint can be applied.

These are explicit integration blockers, not permissive fallbacks.
