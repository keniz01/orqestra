# Local staging deployment

**Status:** Living runbook
**As of:** 2026-12-30

Staging runs on the Apple Silicon MacBook itself. Docker Desktop supplies the
Linux container runtime; no VPS, remote Linux host, SSH deployment, or
Kubernetes cluster is required. The checkout is `~/orqestra`, the host
identifier is `macbook-staging`, and the initial endpoint is
`http://127.0.0.1:8080`.

## Prerequisites

- macOS on Apple Silicon with Docker Desktop installed and running.
- Docker Compose v2, provided by Docker Desktop.
- A checkout at `~/orqestra`.
- Staging-only Keycloak or Authentik settings, tenant database bindings, and
  control-plane database credentials.
- Network access from Docker Desktop to the configured OIDC issuer, model
  provider, tenant databases, and GHCR when pulling release images.

The pinned PostgreSQL image and the pinned Python, Node, and Nginx image
indexes provide ARM variants. Docker Desktop may run an image's Linux
container guest even though the host is macOS.

## Current local verification path

The current application path has been verified with a Keycloak OIDC login,
the React experience, the governed relational planner, and the external host
database at `postgresql://localhost:5432/analysis`. The local reference setup
uses the `shadow` workflow backend and the `reference` model provider. The
bootstrap tenant mapping is target-only and must not contain credentials:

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

Import the validated mapping into the control-plane registry. The application
does not read this file at runtime and does not require an application restart
when bindings are added or changed:

```bash
python3 scripts/import-tenant-bindings.py \
  --file tenant_databases.json \
  --dsn "$ORQESTRA_CONTROL_DATABASE_DSN" \
  --mode local
```

The semantic catalog must describe the active database, including its tables,
columns, and approved relationships. The planner builds parameterized typed
reads from that metadata; it does not hardcode music, customer, or revenue
table names. If the catalog cannot identify one unambiguous relationship path,
planning fails closed.

The local Keycloak browser flow is:

```text
GET /auth/login?tenant=org-1
Keycloak authorization-code login
GET /auth/callback
opaque Redis session + CSRF cookie
```

Keycloak providers may serialize URI-style claims as nested JSON objects. The
control API accepts the exact configured flat claim and the deterministic
nested representation, while rejecting missing or malformed tenant and role
claims. Test credentials and client secrets remain untracked.

## Initial setup

```bash
mkdir -p ~/orqestra
cd ~/orqestra
cp .env.example .env
mkdir -p secrets
chmod 700 secrets
chmod 600 .env
```

Create these local, untracked files with staging-only values:

```text
secrets/postgres_password.txt
secrets/redis_password.txt
secrets/oidc_issuer.txt
secrets/oidc_client_id.txt
secrets/oidc_client_secret.txt
secrets/tenant_databases.json
secrets/control_database_dsn.txt
secrets/model_api_key.txt
secrets/embedding_api_key.txt
```

`.env.example` maps each of these through a `*_FILE` variable; Compose
renders fail closed (`:?`) when any mapped file is missing, so create all
nine before the first `up`. The API key files may contain only a placeholder
when the corresponding local provider does not need a real key.

The local Compose PostgreSQL service is addressed as `postgres` by containers,
so the control DSN normally uses
`postgresql://orqestra:<password>@postgres:5432/orqestra`. Tenant mappings must
contain target-only URLs such as `postgresql://postgres:5432/orqestra`; put
tenant usernames and passwords in the server-owned secret manager reference
`connectors/<org>/<database>`. Tenant targets may use external hostnames. If a
tenant database runs on the MacBook host, use `host.docker.internal` in that
target; do not use Linux-only host-gateway assumptions. Do not publish database
ports.

A tenant may bind several logical databases. Catalog sources resolve to those
databases by source ID: a tenant with one database maps every source to it,
while a tenant with several databases must use catalog source IDs that equal
the logical database IDs. An unbound or ambiguous source fails closed before a
query is built.

Set `ORQESTRA_MODEL_PROVIDER=reference` for the built-in provider. For an HTTP
model provider, set the existing `ORQESTRA_MODEL_PROVIDER`, `ORQESTRA_MODEL`,
`ORQESTRA_MODEL_ENDPOINT`, `ORQESTRA_MODEL_API_KEY_FILE`, and
`ORQESTRA_PROMPT_VERSION` settings in the untracked `.env`. Keep `.env`
and the secret files readable only by the local macOS user. The API key file
may be empty for the reference provider.

For per-tenant routing, set `ORQESTRA_MODEL_ROUTES` (or
`ORQESTRA_MODEL_ROUTES_FILE`) to a JSON object with a non-empty `routes` list.
Each route accepts `org_id` (omit for the default route), `task_kind`
(`goal_plan`), `provider` (`reference` or `http`), `model`, `prompt_version`,
`endpoint` (HTTP only), `api_key_setting` (an uppercase setting name read through
the normal secret-file mechanism), and `timeout_seconds`. Startup fails closed
unless every configured tenant resolves to a route, duplicate routes are
rejected, and each route keeps its own provider instance and circuit breaker.
When the setting is absent, the single route from the legacy model settings
above is used.

Production also requires an S3-compatible bucket with Object Lock enabled in
COMPLIANCE mode. Set `ORQESTRA_AUDIT_WORM_BUCKET`, optionally
`ORQESTRA_AUDIT_WORM_ENDPOINT`, and retain the default
`ORQESTRA_AUDIT_WORM_RETENTION_DAYS` unless the approved retention policy
requires a longer period. The runtime uses the AWS credential provider chain;
do not place access keys in this repository.

For deterministic local smoke tests, use the optional lightweight mock provider:

```env
ORQESTRA_MODEL_PROVIDER=http
ORQESTRA_MODEL=staging-mock-v1
ORQESTRA_MODEL_ENDPOINT=http://mock-llm:8080/plan
```

Start it with `./scripts/deploy-staging.sh up --mock-llm`. The mock service is
private to the Compose network, accepts the repository's typed `/plan` request,
and returns one allowed capability without calling an external model. It is
not a substitute for validating the real configured model provider.

## Local Keycloak OIDC harness

For a bounded, loopback-only OIDC check, use the pinned Keycloak overlay. It
creates untracked random admin, client, and test-user passwords under
`.local/keycloak/`, imports the `orqestra` realm, configures the
`orqestra-api` client, and verifies discovery plus a password-grant test token
containing the tenant and roles claims consumed by
`packages/control_api/control_api/oidc_client.py`. It also provisions a second
independent realm `orqestra-b` (tenant `org-2`, client `orqestra-api-b`) and
writes the server-owned tenant issuer registry to
`.local/keycloak/tenants.json`:

```bash
./scripts/setup-local-keycloak.sh
ORQESTRA_TEST_OIDC_TENANTS_FILE=.local/keycloak/tenants.json \
ORQESTRA_TEST_OIDC_USER_PASSWORD_FILE=.local/keycloak/test-user-password \
  pytest tests/integration/test_federation_live.py
```

The federation tests authenticate one tenant per issuer and verify that
tokens from one issuer are rejected for the other tenant, that a registered
issuer cannot serve a different tenant's claim, and that tampered tokens fail.

The harness listens on `127.0.0.1:8180` and is independent of the production
Compose stack. Stop and remove it without deleting its data with:

```bash
docker compose -p orqestra-keycloak -f docker-compose.keycloak.yml down
```

Do not use the harness issuer, client, or test credentials for staging or
production, and do not commit `.local/` or other generated secret files.

## Enterprise SAML and SCIM

SAML is terminated by the identity provider, not by this application. Configure
Keycloak or Authentik as a broker: register the enterprise IdP as a SAML
identity provider in the broker realm, map its subject to `sub`, and propagate
the tenant and roles claims consumed by
`packages/control_api/control_api/oidc_client.py`. The control service keeps
speaking OIDC only; no SAML assertion is parsed in application code. Direct SP
support is not implemented.

The brokered flow is reproducible locally. The harness configures a second
Keycloak realm as the SAML IdP, a SAML client for the broker, and the broker
identity provider, then verifies the complete login:

```bash
./scripts/setup-local-saml-broker.sh
python3 scripts/verify-saml-broker.py .local/keycloak/saml-user-password
```

The verifier drives the browser flow with curl's cookie jar (SAML request,
IdP login, broker response, OIDC callback) and requires a session-protected
API call to return HTTP 200.

SCIM provisioning is handled by the control API. Set `ORQESTRA_SCIM_CREDENTIALS`
to a JSON object mapping each tenant to an uppercase setting name that holds its
bearer token, for example `{"org-1": "ORQESTRA_SCIM_TOKEN_ORG1"}`. Each token is
read through the normal `_FILE`-first setting mechanism, must be unique per
tenant, and is presented as `Authorization: Bearer`. The tenant is derived from
the token, never from the request body. `externalId` is required and must equal
the OIDC `sub` of the user, because deactivation revokes sessions issued before
the deactivation timestamp. Token settings are dynamic, so pass them to the
Compose service through a local override or the deployment environment.

SCIM endpoints are `GET/POST /scim/v2/Users` and
`GET/PUT/PATCH/DELETE /scim/v2/Users/{id}`. Supported User fields are
`userName`, `externalId`, and `active`; `password` and `groups` are rejected.
Deactivation (PATCH `active=false`, DELETE, or PUT with `active=false`) keeps
the directory record and revokes existing sessions.

## MCP tool endpoint

The control service can host the governed-read MCP tool surface at
`POST /api/mcp`. It is disabled by default. Enable it with
`ORQESTRA_MCP_ENABLED=true` and provide a delegation signing secret of at least
32 bytes through `ORQESTRA_DELEGATION_SECRET` or
`ORQESTRA_DELEGATION_SECRET_FILE`. Requests must present a signed delegation
token both as `Authorization: Bearer` and inside the tool call. Tokens are
checked against tenant-owned agent identities in `agent_identities`, the kernel
resolves only server-owned database bindings, and every call is audited. Add
the secret through a deployment override; the default Compose stack does not
mount it.

## Workflow schedules

Tenant schedules are stored in `workflow_schedules` and executed by Temporal
Schedules, so the Temporal backend and worker must be deployed. `POST
/api/schedules` plans the goal once with the same governed planner and stores
the typed steps; `GET /api/schedules`, `POST /api/schedules/{id}/pause`,
`POST /api/schedules/{id}/resume`, and `DELETE /api/schedules/{id}` operate
them. Mutations require schedule ownership or a role in
`ORQESTRA_SCHEDULE_ROLES` (default `admin`). Each run gets a run-scoped
execution identity, and schedules cannot be created for plans that require
interactive approval. Operational-health schedules run the catalog-freshness
and audit-chain check agent.

## Deploy locally

The deployment script checks Docker Desktop and Compose v2, validates required
secret files through Compose rendering, builds local application images, starts
the default services (`postgres`, `redis`, `control`, `web`, `opa`) plus the
local Caddy reverse proxy, waits for health checks, and probes the proxy
endpoint:

```bash
cd ~/orqestra
export ORQESTRA_CADDY_IMAGE=caddy:<version>@sha256:<digest>
./scripts/deploy-staging.sh up
```

The staging override removes the web container's host binding; Caddy is the
only published service. Docker Compose v2 scaling is explicit, so a
replica-ready run uses:

```bash
./scripts/deploy-staging.sh up --control-replicas 2 --web-replicas 2
```

Do not add `deploy.replicas` to ordinary Compose files. The web proxy resolves
scaled `web` containers through Docker DNS, and each web replica resolves
scaled `control` containers through Docker's embedded resolver.

The web container's Nginx configuration listens on HTTP port 8080 inside the
Docker network. Caddy is the HTTPS boundary in the Web01 overlay and forwards
the browser's `/`, `/api/`, and `/auth/` traffic to the web service. Therefore
the OIDC redirect URI and `ORQESTRA_ALLOWED_ORIGINS` must use the Caddy HTTPS
hostname, not the internal web port.

To run the full production service shape - Temporal server, UI, and worker,
the embedding job worker, and the local Secrets Manager emulator - use one
command:

```bash
./scripts/deploy-staging.sh up --full
```

`--full` is equivalent to `--temporal --embedding-worker --ministack`; the
individual flags can be combined as needed. Set
`ORQESTRA_WORKFLOW_BACKEND=temporal` in `.env` when Temporal should be
authoritative, and layer untracked local overrides (host loopback mappings,
published ports) with `ORQESTRA_COMPOSE_OVERRIDE=<file>`. Tear the full shape

With `--temporal`, the Temporal frontend runs with TLS. `deploy-staging.sh`
generates (once) a local CA and server certificate in the gitignored
`.local/temporal-tls/` through `scripts/setup-local-temporal-tls.sh`, mounts
only the files each service needs read-only, and configures `control` and
`temporal-worker` with `ORQESTRA_TEMPORAL_TLS=true` and
`ORQESTRA_TEMPORAL_TLS_CA_FILE`. To rotate, delete `.local/temporal-tls/` and
redeploy.

The harness also generates a client certificate. Mutual TLS is verified through
an nginx gRPC proxy that requires a client certificate:

```bash
./scripts/test-temporal-mtls.sh
```

The script brings up the proxy and runs the tests with the material in
`.local/temporal-tls/` (override with the `ORQESTRA_TEST_TEMPORAL_MTLS_*`
variables). The tests fail without the client certificate, connect with it,
and cover expired, rotated, and untrusted-CA certificates. Native frontend
client-auth is not viable with the auto-setup image because its internal
clients cannot present certificates. Production Temporal auth policy and
certificate ownership remain operator-owned.

Create the dedicated staging namespace and verify namespace isolation:

```bash
./scripts/setup-local-temporal-namespace.sh
ORQESTRA_TEST_TEMPORAL_ADDRESS=localhost:7233 \
ORQESTRA_TEST_TEMPORAL_CA_FILE=.local/temporal-tls/ca.crt \
  pytest tests/integration/test_temporal_namespace_live.py
```

Set `ORQESTRA_TEMPORAL_NAMESPACE=orqestra-staging` for staging workloads.
The test starts a workflow in the staging namespace and verifies it is not
visible from a client connected to another namespace.
down with `./scripts/deploy-staging.sh down --full`.

The control service initializes the schema from
`migrations/001_control_plane.sql` when it starts. There is no separate
migration container or command. A migration failure makes the control
container unhealthy and the deployment command fails; do not bypass that
failure.

Provision database roles separately from application startup after the schema
is initialized:

```bash
psql "$ORQESTRA_CONTROL_DATABASE_DSN" \
  --file scripts/provision-postgres-roles.sql
```

The script creates `orqestra_control_runtime` for control-plane and governed
catalog writes, and `orqestra_tenant_readonly` for connector queries. The
connector secret should reference credentials for the latter role. Do not
grant the tenant role write privileges, do not give it `BYPASSRLS`, and do not
run the provisioning script with application credentials. Re-run it only as a
deployment administrator when schema objects or default privileges change.

When using the local mock provider, set the three mock settings above before
starting the profile:

```bash
./scripts/deploy-staging.sh up --mock-llm
```

To deploy immutable images published by the release workflow instead of
building locally:

```bash
docker login ghcr.io
export ORQESTRA_IMAGE_REGISTRY=ghcr.io/keniz01/orqestra
export ORQESTRA_IMAGE_TAG=v0.1.0
export ORQESTRA_POSTGRES_DIGEST=sha256:<digest-of-postgres-v0.1.0>
export ORQESTRA_CONTROL_DIGEST=sha256:<digest-of-control-v0.1.0>
export ORQESTRA_WEB_DIGEST=sha256:<digest-of-web-v0.1.0>
./scripts/deploy-staging.sh up --pull
```

Use an immutable release tag and the matching per-image digests, never
`latest` or `edge`. The production overlay refuses to render without digest
variables, so a pulled deployment always runs the exact images that were
verified. GHCR credentials remain in Docker's local credential store and must
not be written to this repository.

## Verify and operate

```bash
curl --fail http://127.0.0.1:8080/healthz
docker compose ps
docker compose logs --tail=100 control web postgres
```

`/healthz` confirms the HTTP process; `/readyz` is also checked inside the
control container because the control port is intentionally not exposed on the
MacBook. Authenticated workflow checks must use the configured OIDC issuer and
staging tenant data. Verify that two tenants cannot read each other's data.

```bash
./scripts/deploy-staging.sh status
./scripts/deploy-staging.sh restart
./scripts/deploy-staging.sh down
```

`down` stops and removes containers but preserves the named PostgreSQL volume.
Do not use `docker compose down --volumes` unless intentionally destroying
local staging data. The MacBook is not assumed to be continuously available;
start Docker Desktop and run the `up` command when staging is needed.

## Startup prerequisites

The control service fails closed at startup (or reports not-ready) when a
prerequisite is absent; there is no permissive fallback:

| Prerequisite | Enforced where | Failure behavior |
|---|---|---|
| Tenant database bindings | `scripts/import-tenant-bindings.py` imports validated bootstrap JSON; runtime reads the durable control-plane registry | Registry unavailable fails closed; `/readyz` does not fall back to JSON |
| Control PostgreSQL | `ORQESTRA_CONTROL_DATABASE_DSN[_FILE]` required; `check_ready()` in `/readyz` | Startup raises without DSN; readiness fails if unreachable |
| OIDC | `OidcClientConfiguration.from_environment()`; production requires HTTPS issuer/redirect | Startup raises on missing/insecure production config |
| Redis sessions | `OpaqueSessionStore.from_environment()` requires `ORQESTRA_SESSION_REDIS_URL[_FILE]`; readiness checks the backend | Startup raises without URL; readiness fails if unreachable |
| OPA policy | `OpaPolicyService.from_environment()`; readiness checks OPA health | Readiness fails; policy evaluation fails closed per request |
| Immutable audit (WORM) | `ORQESTRA_ENVIRONMENT=production` requires `ORQESTRA_AUDIT_WORM_BUCKET` | Startup raises in production without a bucket |
| Connector egress/secrets | Server-owned bindings only; egress denied before secret resolution at execution time | Startup has no connector credentials; requests fail closed |
| Embeddings | Production requires a configured `ORQESTRA_EMBEDDING_PROVIDER` (`ollama`/`openai`) | Startup raises in production when unset/`none` |
| Model planning | `ORQESTRA_MODEL_PROVIDER` defaults to the deterministic reference planner; electing `http` additionally requires `ORQESTRA_MODEL_ENDPOINT`. `ORQESTRA_MODEL_ROUTES[_FILE]` optionally overrides per tenant and must cover every configured tenant. | Startup raises on a non-allowlisted provider, duplicate route, or uncovered tenant; every plan is policy-validated before execution in both modes |

Secret values are read through `<NAME>_FILE` first and plain environment
second (`control_api.settings`), so approved secret-file injections
cannot be silently overridden by environment copies.

## Temporal workflow backend

Workflow execution runs on Temporal by default
(`ORQESTRA_WORKFLOW_BACKEND=temporal`; the alternative is `shadow` for
dual-run comparison). The default Compose stack defines a `temporal-worker`
profile service, but workflows only progress when both the worker and a
Temporal server are running:

```bash
# one-time: password file for the local Temporal Postgres
export TEMPORAL_DB_PASSWORD_FILE="$PWD/.secrets/temporal-db-password"
export TEMPORAL_DB_PASSWORD="$(cat "$TEMPORAL_DB_PASSWORD_FILE")"

# Temporal server + UI (loopback port 7233, namespace "default")
docker compose -f docker-compose.wave2-temporal.yml up -d --wait

# control stack with the worker profile enabled
docker compose --profile temporal-worker up -d --wait
```

Point `ORQESTRA_TEMPORAL_ADDRESS`, `ORQESTRA_TEMPORAL_NAMESPACE`, and
`ORQESTRA_TEMPORAL_TASK_QUEUE` at that server (defaults in `.env.example`
already match). Without the worker, reads are accepted but their workflows
never advance — a healthy `control` alone is not a working staging stack.
See `docs/temporal-migration-design.md` for the ownership split and
`docs/security-hardening-wave2-operations.md` for the Temporal harness notes.

## Embedding worker

Catalog and memory embeddings are written by the durable
`embedding-worker` Compose profile
(`packages/memory_service/memory_service/embedding_worker.py`). It supports
tenant-scoped claiming, crash recovery, bounded retries, vector validation,
durable state transitions, and audit events. Enable it with:

- `ORQESTRA_EMBEDDING_PROVIDER=ollama` (or `openai` for a remote provider)
- `ORQESTRA_EMBEDDING_MODEL=qwen3-embedding:4b`
- `ORQESTRA_EMBEDDING_ENDPOINT=http://localhost:11434/v1/embeddings`
- `ORQESTRA_EMBEDDING_ORG_IDS=<comma-separated server-owned organization IDs>`
- `ORQESTRA_EMBEDDING_SHARD_INDEX=0` and
  `ORQESTRA_EMBEDDING_SHARD_COUNT=<number-of-embedding-workers>` to divide the
  configured tenant list across identical worker replicas. Shard indices are
  zero-based and each worker must receive a unique index; the count must not
  exceed the configured organization count.
- the Ollama model pulled locally: `ollama pull qwen3-embedding:4b`

```bash
./scripts/deploy-staging.sh up --embedding-worker
```

The default starts one worker with shard index `0` and shard count `1`.
For repeatable multi-worker staging, launch named one-off containers with
explicit, non-overlapping assignments:

```bash
./scripts/deploy-staging.sh up --embedding-worker-replicas 2
./scripts/deploy-staging.sh status --embedding-worker-replicas 2
./scripts/deploy-staging.sh down --embedding-worker-replicas 2
```

The replica count must be positive and no greater than the number of unique
IDs in `ORQESTRA_EMBEDDING_ORG_IDS`. Each worker is assigned
`ORQESTRA_EMBEDDING_SHARD_INDEX=0..COUNT-1`; workers only claim jobs for
organizations in their assigned shard, so replicas do not duplicate work.
For a deterministic acceptance run, set two or more known organization IDs,
start the workers with the command above, create one embedding job per
organization, and verify each job completes once while `status` shows the
named workers. The live test can then be run with:

```bash
pytest -m live tests/integration/test_embedding_worker_live.py
```

With `ORQESTRA_EMBEDDING_PROVIDER=none`, writes remain durable and enqueue
jobs but no embedding request is made. Keep provider keys server-side through
the Docker secret mechanism; never expose them to browser or planning
clients.

## Rotation, rollback, and incident response

- **Connector secret rotation:** rotate the JSON secret in AWS Secrets Manager
  (or the local emulator) under the binding's `connectors/<org>/<database>`
  reference; the runtime role reads are audited by the secret manager.
  Rotation needs no redeploy. Use
  `python3 scripts/rotate-connector-secret.py --org <org> --credential connectors/<org>/<database> --value-file <new-secret-file>`
  to write the new value, verify the read-back, and append redacted
  `credential.rotated` evidence; `scripts/record-rotation-evidence.py` records
  evidence alone when rotation is performed by another tool.
- **Session/identity rotation:** OIDC signing-key rotation is owned by the
  issuer; existing opaque sessions remain valid until TTL or explicit
  revocation. Revoke sessions server-side (Redis) when credentials are
  suspected compromised — corrupt or revoked tokens fail closed at resolution.
- **Recovery gate:** before a staging promotion, run
  `./scripts/test-staging-recovery.sh`. It validates the Compose-backed
  PostgreSQL restart and backup/restore paths and the repository's focused
  reliability checks.
- **Image rollback:** redeploy the previous release's tag **and digests**
  (`ORQESTRA_IMAGE_TAG` + `ORQESTRA_*_DIGEST`); the production overlay refuses
  digest-less deploys. Database schema changes are additive-only in
  `migrations/`; roll back by forward-fixing rather than editing applied
  migrations, and restore from operator backups if data must be rewound.
- **Incident first steps:** (1) preserve evidence — `governance_events` is
  append-only and WORM copies are compliance-retained; never delete rows to
  "clean up". (2) Revoke affected sessions and rotate the implicated connector
  secrets. (3) Check readiness/logs (`docker compose logs control postgres`)
  and the audit trail for the tenant/workflow IDs involved. (4) Keep
  `/readyz` failing (stop the control service) rather than serving degraded
  traffic while prerequisites are unmet.
- **Evidence retention:** governance events and WORM objects follow the
  bucket/Object Lock retention configured at deploy time
  (`ORQESTRA_AUDIT_WORM_RETENTION_DAYS`, default 2555). Legal hold is an
  operator action on the bucket; application code never deletes audit rows.
  Legal hold was verified against the local Object Lock store: a held object
  version rejects deletion even after retention expiry, and deletes only after
  the hold is released.
- **Evidence read-back:** `python3 scripts/verify-audit-evidence.py --org <org>`
  recomputes every retained object hash, cross-checks it against the ledger,
  and fails on any missing, extra, or tampered object.

## Networking and optional HTTPS

Compose keeps `frontend` and `backend` networks private to the stack and binds
the web port to loopback only. Containers make outbound HTTPS connections
directly through Docker Desktop. No database or internal service is exposed
publicly, and TLS verification must remain enabled.

Localhost is sufficient for initial staging. If OIDC callbacks, webhooks, or
other external redirects require HTTPS, use an approved HTTPS tunnel to the
loopback web port and register only that temporary callback URL. The tunnel is
optional, must be access-controlled, and is not part of the baseline staging
deployment.

The Linux web01 deployment is different: it uses the repository's Caddy edge
with an internal CA and private staging hostnames. See
`docs/web01-staging.md`; do not reuse the local tunnel or MiniStack overlay on
web01.

## Troubleshooting

- **Docker unavailable:** start Docker Desktop and wait for `docker info` to
  succeed.
- **Compose validation fails:** check every `*_FILE` path in `.env`; files must
  exist and contain staging-only values.
- **Control is not ready:** inspect `docker compose logs control postgres`.
  Check the control DSN, OIDC settings, tenant JSON, and external database
  reachability.
- **External database is unreachable:** use a resolvable hostname or
  `host.docker.internal` for a service on the MacBook host; do not expose the
  database to the public internet.
- **GHCR pull fails:** authenticate with `docker login ghcr.io` and verify the
  registry, immutable tag, and per-image digests. Missing or mismatched digest
  variables fail closed before any container starts. Local build mode does not
  require GHCR.
- **Resource pressure:** stop unneeded Docker workloads, keep only the
  staging services you are actively using, and retain the PostgreSQL named
  volume. Do not
  reduce health checks or authentication to make the stack appear healthy.

Back up the staging PostgreSQL volume or database independently before
destructive testing. Production credentials, production tenant bindings, and
production image tags must not be used in this environment.

## Staging completion record

Record this without secret values when a staging deployment is accepted:

```text
Staging host: macbook-staging
Checkout: ~/orqestra
Release tag or local commit:
Control image digest:
Web image digest:
Health probe:
Readiness probe:
Tenant isolation:
Provider connectivity:
Tenant database connectivity:
Restart recovery:
Backup/restore:
Rollback:
Operator:
Date:
```
