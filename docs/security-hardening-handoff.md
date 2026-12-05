# Security Hardening Handoff

**Status:** In progress
**As of:** 2026-12-05
**Repository:** `keniz01/orqestra`

## Current state

`main` is clean and synchronized with `origin/main` at commit `19cb78e`.
Security hardening through the Phase 1 application boundary, Phase 2 OPA
cutover, the Phase 3 workflow-isolation slice, the Phase 6 audit boundary, the
Phase 7 data-governance slice, and the Phase 8 AI/connector slice is merged
through PRs #99 through #110. Wave 1 additionally includes production OIDC
HTTPS validation, explicit audit WORM configuration coverage, and connector
secret-reference/egress-policy contracts, plus a passing pip-audit dependency
gate.

The dependency-ordered Wave 2 implementation plan is in
[`docs/security-hardening-wave2-handoff.md`](security-hardening-wave2-handoff.md).

The production path uses PostgreSQL for memory and semantic catalog
persistence, with tenant RLS, explicit tenant predicates, 1536-dimensional
pgvector storage, and a server-side embedding provider. The local Compose path
uses the OpenAI-compatible Ollama endpoint with `qwen3-embedding:4b`.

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

### 1. Operate the self-hosted OIDC provider

The application requires an operator-managed Keycloak or Authentik issuer.
Authlib performs discovery and the authorization-code flow; Redis stores
opaque browser sessions and server-side access tokens. Provider deployment,
MFA, and lifecycle integration remain outside this repository. For production,
set `ORQESTRA_ENVIRONMENT=production`, use HTTPS for both
`ORQESTRA_OIDC_ISSUER` and `ORQESTRA_OIDC_REDIRECT_URI`, register the exact
HTTPS callback with the provider, and do not place credentials in either URL.
The application now rejects insecure or credential-bearing production URLs at
startup.

### 2. Validate and deploy the durable embedding worker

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

### 3. Validate the catalog write boundary

The catalog write contract now receives a trusted `Principal` and enforces:

- principal organization equals the source organization;
- `app.org_id` is set from the trusted principal, not request data;
- cross-tenant writes fail before persistence;
- ingestion and adapter tests exercise both authorized and rejected paths.

Relevant files:

- `packages/semantic_catalog/semantic_catalog/postgres_repository.py`
- `packages/semantic_catalog/semantic_catalog/repository.py`
- `packages/semantic_catalog/semantic_catalog/semantic_repository.py`

### 4. Enable provider-backed embeddings deliberately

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

## Broader hardening still remaining

The canonical roadmap remains `docs/security-hardening-plan.md`. Remaining
work is:

- complete database-level tenant isolation and dedicated read-only roles;
- consolidate the custom query security boundary;
- replace the custom workflow engine with Temporal;
- complete Presidio/OpenMetadata or DataHub integration and memory lifecycle
  enforcement;
- wire the connector secret-reference and explicit egress-policy contracts to
  production secret-manager and adapter-specific network enforcement;
- delete obsolete deployment and dependency paths.

Do not delete compatibility code or workflow tables until the corresponding
replacement is live, historical data is verified, and migration tests cover
retry, cancellation, recovery, and replay behavior.

## Delivery sequence

For remaining hardening work, use one branch and a small, reviewable commit
per coherent unit. Open a pull request for every pushed branch, run focused
tests plus the full Python, Compose, OPA, frontend, and live PostgreSQL checks,
and merge only after required CI checks pass.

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
