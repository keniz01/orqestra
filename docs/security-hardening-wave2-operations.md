# Wave 2 external systems and acceptance

This document records the operator-owned prerequisites for Wave 2. Repository
code and Compose definitions can be prepared here, but production evidence
requires access to the named external systems.

## Selected deployment contract

- **Production connector secrets:** AWS Secrets Manager, using the existing
  `Boto3SecretsManagerResolver`.
- **Local/staging secret-manager compatibility:** MiniStack Secrets Manager.
  It implements the AWS Secrets Manager API used by the adapter, requires no
  account or license token, and is isolated to the local overlay.
- **Not selected:** LocalStack, the ambiguous "AWS Emulator" label, and
  `ghcr.io/bearlike/simple-secrets-manager`. Current LocalStack startup
  requires a license token, while Simple Secrets Manager is a separate
  self-hosted secrets API rather than the AWS Secrets Manager contract.
- **Workflow runtime:** pinned Temporal server with PostgreSQL persistence.
  The Compose layer is production-shaped but still requires production
  namespace, TLS/authentication, backup, and external database evidence.
- **Governance:** Presidio plus OpenMetadata. Presidio provides analysis and
  anonymization services; OpenMetadata is configured for externally managed
  MySQL, search, and ingestion services.

## What the reference repository provides

`secure-db-access-gateway` provides reusable implementation patterns, not
provisioned production systems:

- `sql_query_api/scripts/setup_least_privilege_gateway_role.sql` provides the
  fail-closed read-only role and privilege verification.
- `shared/shared_secrets/secrets.py` provides environment and `*_FILE` secret
  loading.
- `docker-compose.yml` provides PostgreSQL, Redis, OPA, credential rotation,
  network separation, and hardened container defaults.
- `secrets/tenant_databases.local.json` is a local-only credential/config
  artifact and must not be copied into this repository or committed.
- No OIDC provider, WORM bucket, Temporal service, Presidio service, or
  OpenMetadata/DataHub production endpoint is provisioned by that repository.

## Operator actions

The owner of each system must complete these actions without placing secret
values in GitHub:

1. **OIDC:** provision a self-hosted issuer, client, redirect URI, signing-key
   rotation, and test users/tenants. Record only the issuer URL, client ID,
   redirect URI, and acceptance evidence.
2. **AWS Secrets Manager:** create one JSON secret per server-owned connector
   reference such as `connectors/<org>/<database>`. Store only supported
   fields (`dbname`, `host`, `port`, `user`, `password`, TLS fields), restrict
   read access to the Orqestra runtime role, enable rotation, and record
   rotation/unavailable-secret evidence.
3. **PostgreSQL roles:** run the Orqestra role provisioning script against each
   tenant database as a database administrator, then run the role smoke tests
   for allowed reads, denied writes, denied bypass, and missing tenant context.
   The password must be supplied out-of-band to `psql`; never put it in a
   script, fixture, command transcript, or Compose file.
4. **Egress:** provide the exact tenant database host/port allowlist and the
   production network policy that enforces it. A logical database ID alone is
   not acceptance evidence.
5. **WORM audit storage:** provision an Object Lock-enabled S3-compatible
   bucket in compliance mode, define retention and legal-hold ownership, and
   provide the endpoint, bucket, region, and evidence-retention policy.
6. **Temporal:** provision the production namespace, worker identity, TLS/auth
   policy, persistence/backup policy, and a test workflow. Record retry,
   timeout, cancellation, replay, idempotency, rollback, and historical
   ownership results before removing legacy workflow tables. Repository
   contracts and time-skipping tests are implemented in
   `packages/temporal_workflows/` (see `docs/temporal-migration-design.md`);
   the provisioned-namespace evidence and caller cutover remain.
7. **Presidio/OpenMetadata:** provision OpenMetadata's external PostgreSQL and
   ingestion endpoints. Local Compose provides OpenSearch; production should
   use an authenticated, TLS-protected OpenSearch/Elasticsearch service.
   Verify that Presidio redacts tenant-scoped sensitive fields before metadata
   submission. Record classification, lineage, retention, deletion, and
   failed-integration evidence.

## Governance integration evidence

Repository-provided evidence (behavior proven by tests without live
endpoints):

- **Presidio redaction boundary** (`packages/memory_service/memory_service/redaction.py`):
  tenant-scoped, fail-closed `TenantScopedRedactionBoundary` over a
  `PresidioRedactionProvider`; cross-tenant calls and provider failures raise
  without echoing input or provider detail.
- **OpenMetadata submission boundary** (`packages/governance/governance/submission.py`):
  `OpenMetadataSubmissionClient` redacts every description through the
  configured redactor before any bytes leave the process, fails closed with
  sanitized `SubmissionError` on redaction/transport/response failures, and
  records immutable `governance.submitted` / `governance.submission_failed`
  events with identifiers only.
- **Memory retention and deletion** (`MemoryLifecycleService` over every memory
  store): tenant-scoped `delete` and `purge_expired` are audited with
  identifier-only `memory.record.deleted` / `memory.retention.purged` events;
  expired records are unreadable before purge, and live PostgreSQL acceptance
  tests prove forced RLS keeps lifecycle actions tenant-scoped.

Operator-owned remaining evidence: provisioned Presidio and OpenMetadata
endpoints with verified classification, lineage, retention, and deletion
records in the live systems (operator action 7 above).

Local-staging findings (2026-12-12, Wave 3 close-out): Presidio compose
verified live (analyze/anonymize round-trip redacts PII; cross-tenant denied).
The OpenMetadata overlay now bootstraps correctly: a one-shot
`openmetadata-migrate` service (`./bootstrap/openmetadata-ops.sh migrate`)
runs before the server (`service_completed_successfully`); the GC-log tmpfs
and `no-ssl` pipeline default are fixed. Verified end-to-end locally:
migrate exit 0, server healthy, `scripts/sync-catalog-to-openmetadata.py`
synced a seeded catalog table and the entity read back via
`GET /api/v1/tables/name/<fqn>` with `governance.submitted` audit events.
OM 2.1 create payloads use string FQNs (`service` on databases,
`database` on schemas, `databaseSchema` on tables) and reject a plain
`password` field in stored connection configs.

## Local Compose acceptance

Docker Desktop is installed and available in this environment. Validate the
definitions without secrets:

```bash
./scripts/validate-wave2-compose.sh
```

Start the local AWS-compatible secret-manager emulator:

```bash
export ORQESTRA_AWS_ENDPOINT_URL="http://ministack:4566"
export ORQESTRA_AWS_ACCESS_KEY_ID="test"
export ORQESTRA_AWS_SECRET_ACCESS_KEY="test"
docker compose -f docker-compose.yml -f docker-compose.wave2-secrets.yml \
  up -d --wait
```

Start the Temporal migration harness after creating a local, ignored password
file and exporting `TEMPORAL_DB_PASSWORD` for the Temporal image:

```bash
export TEMPORAL_DB_PASSWORD_FILE="$PWD/.secrets/temporal-db-password"
export TEMPORAL_DB_PASSWORD="$(cat "$TEMPORAL_DB_PASSWORD_FILE")"
docker compose -f docker-compose.wave2-temporal.yml up -d --wait
```

The Temporal image currently accepts `POSTGRES_PWD` as an environment
variable, so local Compose requires the operator to export it from the ignored
secret file. Production deployments must replace this with the platform's
native secret injection or a managed Temporal deployment.

Start Presidio and the OpenMetadata application only after setting the
external PostgreSQL and ingestion variables documented in
`docker-compose.wave2-openmetadata.yml`:

```bash
docker compose -f docker-compose.wave2-presidio.yml up -d
docker compose -f docker-compose.wave2-openmetadata.yml \
  --profile local-search up -d
```

OpenMetadata's official Docker guidance supports PostgreSQL and recommends
external database and search services for production. This deployment uses
PostgreSQL 15 or newer to match the Orqestra data-plane standard. The local
profile provides OpenSearch 2.19.1 with demo security disabled; do not use
that setting for production.

## Verification gates

Every enabled gate has one deterministic command, a fixed scope, and a
fail-closed failure policy. Gates run on isolated GitHub-hosted runners with
`contents: read` (plus `security-events: write` so CodeQL results stay in
GitHub code scanning). No gate requires production credentials, weakens
production defaults, or uploads source, artifacts, or secrets to external
services.

| Gate | Deterministic command | Scope |
|---|---|---|
| Unit and contract tests | `python -m pytest -q` (CI job `python`) | `pyproject.toml` `testpaths` for all packages plus `tests/integration` |
| Python lint | `ruff check --select F packages tests` (CI job `python-lint`) | undefined names, unused imports, and unused variables in `packages/` and `tests/` |
| Python type checking | `mypy packages/*/` (CI job `python-typecheck`, config in `pyproject.toml` `[tool.mypy]`) | production packages under `packages/` (tests excluded by config); full cross-package resolution |
| Dependency audit | `pip-audit --skip-editable` (CI job `python`) | installed runtime dependencies |
| Frontend lint and build | `npm ci && npm run lint && npm run build` (CI job `frontend`) | `apps/experience-web` |
| Compose and image build | `./scripts/validate-compose.sh`, `./scripts/validate-wave2-compose.sh`, `docker build` of `Dockerfile.control` and `Dockerfile.web` (CI job `compose`) | every Compose overlay and production Dockerfile |
| OPA policy tests | `./scripts/test-opa.sh` (CI job `opa`) | `opa/policies` format plus allow/deny tests |
| Security baseline | `./scripts/check-security-baseline.sh` (CI job `security-baseline`) | forbidden production imports and sinks |
| Live PostgreSQL acceptance | `./scripts/test-live-postgres.sh` (CI job `live-postgres`) | forced RLS, deployment roles, read-only connector execution, append-only audit against real PostgreSQL |
| Python static analysis | `bandit --recursive packages --exclude '*/tests/*' --severity-level high` (security-gates job `bandit`) | high-severity security findings in `packages/` |
| SAST rules | `semgrep scan --config p/python --error --exclude tests --exclude node_modules` (security-gates job `semgrep`) | Python security rules |
| Secret scanning | `gitleaks/gitleaks-action@v2` with full history (security-gates job `secrets`) | entire Git history |
| Code scanning | `github/codeql-action` for Python and JavaScript/TypeScript (security-gates job `codeql`) | repository source |
| Container scanning | Trivy against the `Dockerfile.control` image, `CRITICAL,HIGH`, unfixed ignored, `exit-code: 1` (security-gates job `container`) | control image OS and library packages |
| OWASP ZAP baseline | `./scripts/run-zap-baseline.sh` (workflow `zap-baseline`, weekly + manual) | unauthenticated public surface of an isolated loopback deployment with generated test credentials; never staging/production |

Findings policy: every enabled gate currently passes with zero recorded
findings. Any new finding must be fixed before merge or recorded in
[`security-exception-register.md`](security-exception-register.md) with an
owner, expiry, and removal issue.

Negative-test inventory required by the Wave 2 handoff:

| Area | Tests |
|---|---|
| OIDC | `control_api/tests/test_oidc_client.py` (replayed/unknown state, dotted claim serialization, production HTTPS), `control_api/tests/test_auth_flow.py` |
| Sessions and CSRF | `control_api/tests/test_session_auth.py` (CSRF required, cross-site rejection, secure host-only cookies, production cookie invariants), `control_api/tests/test_session_store.py` (server-side opacity, corrupt-token revocation) |
| Tenant isolation | `tests/integration/test_live_postgres.py` (forced-RLS context matching for every retained table, provisioned-role acceptance, missing context, cross-tenant writes) |
| OPA failures | `execution_kernel/tests/test_policy_service.py` (timeout, unavailable, malformed, tenant mismatch all fail closed), `execution_kernel/tests/test_opa_policy_service.py` |
| Connector boundaries | `connector_execution/tests/` (egress denial before secret resolution, sanitized secret errors, unsupported credential fields, mutation rejection), `tests/integration/test_query_pipeline_parity.py` |
| Governance submission and lifecycle | `governance/tests/test_submission.py` (redact-before-send, cross-tenant denial before I/O, sanitized failure categories, audit coverage), `memory_service/tests/test_lifecycle.py` (tenant/ownership-scoped delete and purge, identifier-only audit events), live `test_postgres_memory_lifecycle_is_tenant_scoped` |
| Temporal workflow reliability | `temporal_workflows/tests/test_workflow.py` (bounded retries, lost-response idempotency, cancellation/exhausted-retry terminal audit events), `temporal_workflows/tests/test_contracts.py` (tenant-scoped workflow IDs, shadow verification) |
| Immutable audit delivery | `control_api/tests/test_server.py` (delivery failure propagation, production WORM configuration required) |
| Read-only database execution | live connector mutation rejection, shared-session parity tests, forced-RLS role acceptance |

Deferred: authenticated ZAP scanning (an authenticated context against the
isolated deployment) remains future work; the weekly baseline covers the
unauthenticated surface only. ZAP must never target staging or production.
Python type checking became a required gate in Wave 3 (workstream C): clean
on all production packages with tests excluded by config; enabling it for
test code is future work.

## Evidence required before deletion

Workstream G removal gate: the custom workflow reliability code and tables
(leases, idempotency, cancellations, checkpoints, reports) stay until the
Temporal cutover evidence in this list exists — the repository ships the
contracts, export preflight, and shadow verification, but the provisioned
namespace, dual-run metrics, and caller switch are operator-owned. SQLite and
in-memory authority paths are already excluded from production packaging and
guarded by `scripts/check-security-baseline.sh`; they remain for tests and
local development under the exception register (#73).

Do not delete workflow tables, compatibility adapters, or legacy authority
paths until the evidence bundle contains:

- immutable export manifest, checksums, and tenant ownership report;
- PostgreSQL role and forced-RLS acceptance results for every retained table;
- connector secret rotation, missing-secret, and denied-egress results;
- Temporal retry, cancellation, replay, idempotency, rollback, and cutover
  evidence;
- Presidio redaction and OpenMetadata lineage/retention/deletion evidence;
- staging/live health and rollback results;
- audit references for every migration and removal.
