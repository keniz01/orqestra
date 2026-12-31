# orqestra

An AI-native autonomous data platform for discovering, understanding,
governing, and orchestrating enterprise data across multiple sources.

## Current status

The repository is being built in governed, reviewable slices. The current
foundations include:

- a transport-independent execution kernel;
- trusted principal and server-owned tenant binding contracts;
- deny-by-default capability policy evaluation;
- deterministic `sqlglot` validation for read-only SQL;
- policy-driven masking and result row/byte budgets;
- time-bounded agent delegation with task and agent audit identity;
- tenant-scoped task and plan state transitions;
- explicit tenant-scoped approval requests with separation of duties and expiry;
- append-only governance events with idempotent, tenant-scoped ledger reads;
- a governed read workflow with bounded retries, timeouts, cancellation, and
  evidence-backed results. The local reference setup uses the `shadow` backend;
  Temporal is available for staging and production-like deployments.
- a transport-neutral goal/report control boundary and first React/Vite
  goal-oriented experience;
- a server-bound PostgreSQL adapter that validates reads and enforces
  transaction-level read-only execution and statement timeouts.
- bounded, tenant-scoped context assembly from policy-filtered catalog facts
  and authorized memory records.
- formal task, approval, and governance repository protocols with
  PostgreSQL-backed adapters.
- a catalog-driven relational planner with typed predicates, joins,
  projections, parameterized SQL, relationship authorization, and ambiguity
  fail-closed behavior. Planner logic is dataset-independent; table and
  relationship metadata come from the semantic catalog.
- Authlib OIDC authorization-code login with Redis-backed opaque sessions,
  CSRF protection, and Keycloak-compatible nested dotted-claim handling.

The full documentation index, including architecture and implementation
boundaries, is
[`docs/ai-native-platform-index.md`](docs/ai-native-platform-index.md).
Persistence boundaries are documented in
[`docs/durable-control-plane-repositories.md`](docs/durable-control-plane-repositories.md).

## Development

Python 3.12+ is required. Install the runtime dependency and run the focused
test suites with:

```bash
python3 -m pip install . pytest
python3 -m pytest -q
```

The execution kernel is intentionally transport-independent. Database
connectors, HTTP APIs, model providers, and agent workers must use its typed
contracts rather than bypassing tenant resolution, policy, validation,
masking, budgets, or audit.

The first experience app is in `apps/experience-web`. It expects an
authenticated control API exposing `POST /api/workflows` and
`GET /api/workflows/{trace_id}`. Authentication and principal resolution remain
server-owned; the browser submits goals only.

The browser experience provides two modes:

- **Ask a question** submits a natural-language goal and renders an
  evidence-backed report.
- **Expert SQL** submits an explicitly entered statement to the governed query
  boundary. It does not receive connector credentials or server-owned tenant
  targets.

The Goal workspace examples are intentionally domain-neutral. The planner uses
the tenant's catalog tables, columns, and approved relationships rather than
assuming a customer, revenue, or music schema.

## Local Integration Setup

The local integration setup can use the host PostgreSQL dataset at
`localhost:5432/analysis`. Tenant targets are target-only URLs; credentials
belong in the external secret manager, not in the tenant mapping. This JSON is
a bootstrap/import format; runtime lookups use the durable control-plane registry:

```json
{
  "org-1": {
    "default": {
      "target": "postgresql://localhost:5432/analysis",
      "secret_ref": "connectors/org-1/default"
    }
  }
}
```

Import it after applying the control-plane migrations:

```bash
python3 scripts/import-tenant-bindings.py \
  --file tenant_databases.json \
  --dsn "$ORQESTRA_CONTROL_DATABASE_DSN" \
  --mode local
```

The database currently contains the `music` schema and its catalogued
relationships. For example, `Who sang the song "Ever Blazin"?` resolves
through the catalog relationship graph and returns Sean Paul. The database is
external to this repository; its data is not seeded by Orqestra migrations.

For local Keycloak, start the OIDC flow at `/auth/login?tenant=org-1` and
return through `/auth/callback`. Do not commit test-user passwords, client
secrets, or local Keycloak data.

For production-like HTTPS, use the Caddy edge in the Web01 deployment. The
frontend container serves HTTP internally; Caddy terminates HTTPS and proxies
to the web service. See [`docs/deployment.md`](docs/deployment.md) and
[`docs/web01-staging.md`](docs/web01-staging.md).

The repository includes a minimal Chromium smoke test:

```bash
npm install
npx playwright test --project=chromium
```

The smoke test checks that the experience page loads. Authenticated workflow
verification requires the running OIDC, control API, policy, session, and
tenant-database services.

Run the live PostgreSQL adapter checks with Docker:

```bash
./scripts/test-live-postgres.sh
```

The test Compose file uses a pinned PostgreSQL image, a health check, a
loopback-only port, and automatic volume cleanup. The live test is skipped by
the normal Python suite unless `ORQESTRA_TEST_POSTGRES_DSN` is set.

## Repository guardrails

- `.gitignore` excludes Python caches, virtual environments, build output, and
  local package artifacts.
- No agent receives raw database credentials.
- Policy failures remain fail-closed.
- Read execution remains bounded and read-only.
- Every task and capability invocation must remain tenant-scoped and
  attributable.
