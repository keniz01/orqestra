# Security Hardening Handoff

**Status:** In progress
**As of:** 2026-12-04
**Repository:** `keniz01/orqestra`

## Current state

The PostgreSQL/pgvector persistence foundation is complete and merged through
PR [#66](https://github.com/keniz01/orqestra/pull/66). The production path now
uses PostgreSQL for memory and semantic catalog persistence, with tenant RLS,
explicit tenant predicates, 1536-dimensional pgvector storage, and a
server-side OpenAI `text-embedding-3-small` provider.

Local validation and CI passed:

- `pytest -q`
- `./scripts/validate-compose.sh`
- Python package compilation
- Frontend, OPA, Compose, Python, and live PostgreSQL CI jobs

The worktree is clean on `main`. The only tracked remaining todo is
`openai-embedding-worker`.

## Remaining work

### 1. Implement the durable embedding worker — highest priority

Pending jobs are created by:

- `packages/memory_service/memory_service/postgres_store.py`
- `packages/semantic_catalog/semantic_catalog/postgres_repository.py`

The worker must:

1. Claim jobs atomically using PostgreSQL row locking, for example
   `FOR UPDATE SKIP LOCKED`.
2. Set `app.org_id` before every tenant-scoped read or write.
3. Read only the claimed tenant's source text.
4. Call the configured OpenAI provider with bounded input.
5. Validate the model and exactly 1536 finite vector values.
6. Write the vector and mark the source record ready/completed in one
   transaction.
7. Increment `attempts`, store a sanitized `last_error`, and transition to
   `failed` after a bounded retry limit.
8. Reclaim stale `processing` jobs safely after a worker crash.
9. Emit durable audit events for claim, success, retry, and terminal failure.
10. Never log API keys, embedding content, provider response bodies, or
    cross-tenant identifiers.

The schema already provides the job state needed for this work in
`migrations/001_control_plane.sql`: `pending`, `processing`, `completed`, and
`failed`, plus `attempts` and `last_error`.

Required tests should cover successful processing, malformed provider output,
transient retry, terminal failure, stale-job recovery, duplicate claims, and
cross-tenant denial under actual RLS.

### 2. Tighten the catalog write boundary

`PostgresSemanticCatalog.upsert()` currently derives tenant context from
`DataSourceMetadata.tenant_id`. This is safe only when every caller has already
validated ownership. Change the write contract so the repository receives a
trusted `Principal` or an equivalent server-owned tenant binding, then enforce:

- principal organization equals the source organization;
- `app.org_id` is set from the trusted principal, not request data;
- cross-tenant writes fail before persistence;
- ingestion and adapter tests exercise both authorized and rejected paths.

Relevant files:

- `packages/semantic_catalog/semantic_catalog/postgres_repository.py`
- `packages/semantic_catalog/semantic_catalog/repository.py`
- `packages/semantic_catalog/semantic_catalog/semantic_repository.py`

### 3. Enable OpenAI embeddings deliberately

The default configuration is `ORQESTRA_EMBEDDING_PROVIDER=none`. In that mode,
writes remain durable and enqueue jobs, but no external embedding request is
made. To enable synchronous provider-backed writes, configure:

- `ORQESTRA_EMBEDDING_PROVIDER=openai`
- `ORQESTRA_EMBEDDING_API_KEY_FILE`
- `ORQESTRA_EMBEDDING_ENDPOINT`
- `ORQESTRA_EMBEDDING_TIMEOUT`
- `ORQESTRA_EMBEDDING_MAX_INPUT_CHARS`

Keep the API key server-side through the Docker secret mechanism. Do not expose
it to browser or model-planning clients. The worker should use the same
allowlisted provider and secret-loading boundary.

## Broader hardening still outside the vector milestone

The canonical roadmap remains
`docs/security-hardening-plan.md`. These areas are not established as
complete by PR #66:

- replace custom authentication/session handling with OIDC plus durable opaque
  sessions;
- make OPA the only authorization engine and remove fallback policy paths;
- complete database-level tenant isolation and dedicated read-only roles;
- replace the custom workflow engine with Temporal;
- make audit delivery mandatory and durable;
- remove unsafe data-governance assumptions;
- constrain AI and connector authority;
- delete obsolete deployment and dependency paths.

Do not delete compatibility code or workflow tables until the corresponding
replacement is live, historical data is verified, and migration tests cover
retry, cancellation, recovery, and replay behavior.

## Delivery sequence

Use one branch and small commits per unit of work:

1. `security/embedding-worker`
2. `security/catalog-write-principal`
3. `security/embedding-audit-and-alerting` if audit changes are separated
4. Open a pull request for every pushed branch.
5. Run focused tests, the full Python suite, Compose validation, and live
   PostgreSQL tests before merge.
6. Merge only after required CI checks pass.

## Useful commands

```bash
pytest -q
./scripts/validate-compose.sh
./scripts/test-live-postgres.sh
git status --short --branch
```

## Security invariants

- Production persistence is PostgreSQL-backed; SQLite and in-memory stores are
  local/test implementations only.
- PostgreSQL tenant tables use `FORCE ROW LEVEL SECURITY`.
- Every transaction must set `app.org_id` before tenant-scoped access.
- Application queries must retain explicit `org_id` predicates because
  superusers can bypass RLS in test or administrative environments.
- Embeddings are fixed at 1536 dimensions and use cosine similarity.
- Provider failures must be explicit; never silently mark a job complete.
- Secrets and provider response data must not enter logs, fixtures, or client
  responses.
