# Security Hardening Handoff

**Status:** In progress
**As of:** 2026-12-04
**Repository:** `keniz01/orqestra`

## Current state

The PostgreSQL/pgvector persistence foundation is complete and merged through
PR [#66](https://github.com/keniz01/orqestra/pull/66). The production path now
uses PostgreSQL for memory and semantic catalog persistence, with tenant RLS,
explicit tenant predicates, 1536-dimensional pgvector storage, and a server-side OpenAI-compatible
embedding provider.
The local development and default Compose path now uses the OpenAI-compatible
Ollama endpoint with `qwen3-embedding:4b` at 1536 dimensions.

Local validation and CI passed:

- `pytest -q`
- `./scripts/validate-compose.sh`
- Python package compilation
- Frontend, OPA, Compose, Python, and live PostgreSQL CI jobs

The worktree is clean on `main`. The durable `openai-embedding-worker` is now implemented in
`packages/memory_service/memory_service/embedding_worker.py`. It supports
tenant-scoped claiming, crash recovery, bounded retries, vector validation,
durable state transitions, and audit events. The Compose service is available
under the `embedding-worker` profile and requires the server-owned
`ORQESTRA_EMBEDDING_ORG_IDS` setting.
The catalog write contract now also requires a trusted `Principal` and rejects
cross-tenant writes before opening a persistence connection.

## Remaining work

### 1. Validate and deploy the durable embedding worker

The worker should be validated in the target deployment with:

- `ORQESTRA_EMBEDDING_PROVIDER=ollama`
- `ORQESTRA_EMBEDDING_MODEL=qwen3-embedding:4b`
- `ORQESTRA_EMBEDDING_ENDPOINT=http://localhost:11434/v1/embeddings`
- `ORQESTRA_EMBEDDING_ORG_IDS=<comma-separated server-owned organization IDs>`
- the Ollama model pulled locally with `ollama pull qwen3-embedding:4b`

The worker implementation's focused tests cover successful processing,
malformed provider output, transient retry, terminal failure, stale-job
recovery, duplicate-claim prevention, and tenant scoping. The live PostgreSQL
suite remains required before deployment.

### 2. Validate the catalog write boundary

The catalog write contract now receives a trusted `Principal` and enforces:

- principal organization equals the source organization;
- `app.org_id` is set from the trusted principal, not request data;
- cross-tenant writes fail before persistence;
- ingestion and adapter tests exercise both authorized and rejected paths.

Relevant files:

- `packages/semantic_catalog/semantic_catalog/postgres_repository.py`
- `packages/semantic_catalog/semantic_catalog/repository.py`
- `packages/semantic_catalog/semantic_catalog/semantic_repository.py`

### 3. Enable provider-backed embeddings deliberately

The default configuration is now local Ollama. If
`ORQESTRA_EMBEDDING_PROVIDER=none` is selected, writes remain durable and
enqueue jobs, but no embedding request is made. To enable synchronous
provider-backed writes, configure:

- `ORQESTRA_EMBEDDING_PROVIDER=ollama` for local Ollama, or `openai` for the
  remote provider
- `ORQESTRA_EMBEDDING_MODEL`
- `ORQESTRA_EMBEDDING_ENDPOINT`
- `ORQESTRA_EMBEDDING_TIMEOUT`
- `ORQESTRA_EMBEDDING_MAX_INPUT_CHARS`

For OpenAI, keep the API key server-side through the Docker secret mechanism.
Ollama does not require an API key. Do not expose provider credentials to
browser or model-planning clients. The worker uses the same allowlisted
provider boundary.

## Broader hardening still outside the vector milestone

The canonical roadmap remains
`docs/security-hardening-plan.md`. These areas are not established as
complete by PR #66:

- provision and operate the selected self-hosted OIDC provider for the
  Authlib-backed durable opaque-session boundary;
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
