# Tenant Isolation Inventory

**Status:** Wave 1 baseline
**As of:** 2026-12-05
**Migration:** `migrations/001_control_plane.sql`

This inventory records the repository-owned PostgreSQL tables that carry
tenant-sensitive state. `app.org_id` is transaction-local and must come from a
trusted principal or a server-owned binding. Application queries retain
explicit `org_id` predicates because administrative PostgreSQL roles can
bypass row-level security.

| Table | Tenant key | Database enforcement | Current status |
|---|---|---|---|
| `control_tasks` | `org_id` | Forced RLS; `app.org_id` policy | Complete |
| `governance_events` | `org_id` | Forced RLS; append-only trigger; `app.org_id` policy | Complete |
| `workflow_leases` | — | Dropped by `migrations/002_drop_legacy_workflow_engine.sql` | Removed (Wave 3-E) |
| `workflow_idempotency` | — | Dropped by `migrations/002_drop_legacy_workflow_engine.sql` | Removed (Wave 3-E) |
| `workflow_cancellations` | — | Dropped by `migrations/002_drop_legacy_workflow_engine.sql` | Removed (Wave 3-E) |
| `workflow_checkpoints` | — | Dropped by `migrations/002_drop_legacy_workflow_engine.sql` | Removed (Wave 3-E) |
| `workflow_reports` | `org_id` | Forced RLS; `app.org_id` policy | Complete |
| `memory_records` | `org_id`, `scope_id` | Forced RLS; tenant and scope context | Complete repository slice |
| `catalog_sources` | `org_id` | Forced RLS; `app.org_id` policy | Complete repository slice |
| `semantic_facts` | `org_id` | Forced RLS; `app.org_id` policy | Complete repository slice |
| `catalog_embeddings` | `org_id` | Forced RLS; `app.org_id` policy | Complete repository slice |
| `embedding_jobs` | `org_id` | Forced RLS; `app.org_id` policy | Complete repository slice |

## Migration invariants

- Legacy workflow rows without explicit, non-empty ownership fail migration;
  they are never assigned to a synthetic tenant.
- Every tenant-sensitive transaction sets `app.org_id` before access.
- Memory access additionally sets `app.memory_scope_id`.
- Unknown tenant/database mappings fail closed in the server-owned resolver.
- Production connectors use read-only database roles; credentials and
  physical targets are not request inputs.
- Deployment-managed roles and grants are defined in
  `scripts/provision-postgres-roles.sql`; application startup does not create
  or alter roles.

## Remaining Wave 1 work

1. Verify the inventory against every production query and retained table.
2. Provision and test dedicated read-only roles for tenant databases.
3. Complete migration rehearsal with representative legacy data and a
   referential-integrity report.
4. Consolidate the query boundary after the role and resolver contracts are
   verified.
5. Workflow reliability tables removed at Temporal cutover (migration 002); `temporal_step_results` carries the same forced-RLS tenant policy.
