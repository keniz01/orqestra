# Tenant Isolation Inventory

**Status:** Living inventory
**As of:** 2026-12-18
**Migration:** `migrations/001_control_plane.sql` through `migrations/009_tenant_database_bindings.sql`

This inventory records the repository-owned PostgreSQL tables that carry
tenant-sensitive state. `app.org_id` is transaction-local and must come from a
trusted principal or a server-owned binding. Application queries retain
explicit `org_id` predicates because administrative PostgreSQL roles can
bypass row-level security.

| Table | Tenant key | Database enforcement | Current status |
|---|---|---|---|
| `control_tasks` | `org_id` | Forced RLS; `app.org_id` policy | Complete |
| `governance_events` | `org_id` | Forced RLS; append-only trigger; `app.org_id` policy | Complete |
| `workflow_reports` | `org_id` | Forced RLS; `app.org_id` policy | Complete |
| `memory_records` | `org_id`, `scope_id` | Forced RLS; tenant and scope context | Complete repository slice |
| `catalog_sources` | `org_id` | Forced RLS; `app.org_id` policy | Complete repository slice |
| `semantic_facts` | `org_id` | Forced RLS; `app.org_id` policy | Complete repository slice |
| `catalog_embeddings` | `org_id` | Forced RLS; `app.org_id` policy | Complete repository slice |
| `embedding_jobs` | `org_id` | Forced RLS; `app.org_id` policy | Complete repository slice |
| `temporal_step_results` | `org_id` | Forced RLS; `app.org_id` policy (migration 002) | Complete |
| `approval_requests` | `org_id` | Forced RLS; `app.org_id` policy (migrations 003–004) | Complete |
| `agent_identities` | `org_id` | Forced RLS; `app.org_id` policy (migration 005) | Complete |
| `directory_users` | `org_id` | Forced RLS; `app.org_id` policy (migration 006) | Complete |
| `workflow_schedules` | `org_id` | Forced RLS; `app.org_id` policy (migration 007) | Complete |
| `directory_groups` | `org_id` | Forced RLS; `app.org_id` policy (migration 008) | Complete |
| `directory_group_members` | `org_id` | Forced RLS; `app.org_id` policy (migration 008) | Complete |
| `tenant_database_bindings` | `org_id` | Forced RLS; `app.org_id` policy; monotonic version (migration 009) | Complete |
| `tenant_binding_events` | `org_id` | Forced RLS; `app.org_id` policy (migration 009) | Complete |

The former workflow reliability tables (`workflow_leases`,
`workflow_idempotency`, `workflow_cancellations`, `workflow_checkpoints`)
were dropped by `migrations/002_drop_legacy_workflow_engine.sql` (Wave 3-E).

## Migration invariants

- Legacy workflow rows without explicit, non-empty ownership fail migration;
  they are never assigned to a synthetic tenant.
- Every tenant-sensitive transaction sets `app.org_id` before access.
- Memory access additionally sets `app.memory_scope_id`.
- Unknown tenant/database mappings fail closed in the server-owned resolver.
- Tenant bindings are durable control-plane state; JSON is bootstrap/import only.
- Production connectors use read-only database roles; credentials and
  physical targets are not request inputs.
- Deployment-managed roles and grants are defined in
  `scripts/provision-postgres-roles.sql`; application startup does not create
  or alter roles.

## Remaining work

1. Operator action: apply `scripts/provision-postgres-roles.sql` per tenant
   database and run role smoke tests (wave2 action 3). Applied and smoke-tested
   on local staging (2026-12-21); production tenant databases remain
   operator-owned.
2. `test_every_application_table_enforces_forced_row_level_security` now fails
   the live suite when any deployed table lacks forced RLS or a policy, so the
   inventory cannot drift silently.
3. Workflow reliability tables were removed at Temporal cutover (migration
   002); `temporal_step_results` carries the same forced-RLS tenant policy.
