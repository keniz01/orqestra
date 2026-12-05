# Local staging handoff

This handoff describes the self-managed staging environment for `orqestra`.
The staging host is an Apple Silicon M3 MacBook with 12 GB RAM, identified as
`macbook-staging`. Docker Desktop runs the Linux containers and Docker Compose
v2 manages the stack. The repository checkout is `~/orqestra`; deployment is
performed by the local macOS user.

No separate Linux server, VPS, cloud VM, Kubernetes cluster, remote deploy user,
SSH key, `/opt/orqestra` checkout, or mandatory public HTTPS endpoint is part
of this environment. Do not place secret values in this repository, chat, logs,
or release evidence.

## Architecture

The baseline stack is intentionally small:

- `postgres`: pinned pgvector PostgreSQL with persistent named storage.
- `control`: the authenticated control API, tenant-bound database executor,
  model-provider boundary, and control-plane repositories.
- `web`: the static experience served by Nginx and proxied to `control`.
- `mock-llm`: an optional deterministic provider for local smoke tests only.

The web endpoint is bound to `127.0.0.1:${ORQESTRA_WEB_PORT:-8080}`. The
control port and PostgreSQL port are not published to the host. Compose's
`frontend` and internal `backend` networks provide service-to-service access.
Outbound traffic from containers goes through Docker Desktop to the
operator-managed OIDC issuer, configured model provider, tenant databases, and
GHCR when needed.

The optional `mock-llm` service has no host port and is enabled only with the
`mock-llm` Compose profile. It is a contract test double, not a real language
model and not a replacement for real model-provider acceptance testing.

The Dockerfiles use Linux base images because application containers need a
Linux userspace. That is an implementation detail of Docker Desktop, not a
requirement for a separate Linux staging host. The pinned image indexes include
Apple Silicon ARM variants.

## Handoff procedure

### 1. Prepare the MacBook

Install Docker Desktop for Apple Silicon, start it, and confirm:

```bash
docker info
docker compose version
```

Allocate enough Docker Desktop memory for PostgreSQL, the API, and Nginx while
leaving macOS headroom. The stack should remain lightweight; do not run
unneeded development or database containers alongside it.

### 2. Configure staging secrets

From `~/orqestra`, copy `.env.example` to `.env`, create the `secrets/`
directory, and create the six referenced files with mode `0600` as described
in [`docs/deployment.md`](deployment.md). Use staging-only OIDC, tenant, model
provider, and control-plane values.

The control service initializes its control-plane schema from
`migrations/001_control_plane.sql` during startup. The local control DSN
normally addresses the Compose service as `postgres`; tenant bindings remain
server-owned and tenant-scoped. Do not place credentials directly in Compose
files or commit `.env` or `secrets/`.

### 3. Deploy

For a local build:

```bash
cd ~/orqestra
./scripts/validate-compose.sh
./scripts/deploy-staging.sh up
```

For a release image already published by `.github/workflows/release.yml`:

```bash
docker login ghcr.io
export ORQESTRA_IMAGE_REGISTRY=ghcr.io/keniz01/orqestra
export ORQESTRA_IMAGE_TAG=v0.1.0
./scripts/deploy-staging.sh up --pull
```

The release workflow still builds on GitHub Actions, but deployment and image
pulling happen locally on the MacBook. Record the immutable tag and commit SHA,
not credentials.

For a deterministic local provider smoke test, set these untracked `.env`
values and enable the optional profile:

```env
ORQESTRA_MODEL_PROVIDER=http
ORQESTRA_MODEL=staging-mock-v1
ORQESTRA_MODEL_ENDPOINT=http://mock-llm:8080/plan
```

```bash
./scripts/deploy-staging.sh up --mock-llm
```

### 4. Verify

```bash
curl --fail http://127.0.0.1:8080/healthz
docker compose ps
docker compose logs --tail=100 control web postgres
```

The deployment script also checks control `/healthz` and `/readyz` from inside
the private Compose network. Complete an authenticated staging request through
the configured OIDC issuer, verify tenant isolation, and verify that the
configured tenant database is reachable.
The mock provider is suitable only for local contract smoke tests; real model
provider connectivity must still be tested separately for staging acceptance.

### 5. Recovery and rollback

Run the local recovery gate before a staging promotion:

```bash
./scripts/test-staging-recovery.sh
```

This validates the Compose-backed PostgreSQL restart and backup/restore paths
and runs the repository's focused reliability checks. For an application
rollback, select a previously validated immutable tag and recreate only the
application services:

```bash
export ORQESTRA_IMAGE_TAG=v0.0.9
docker compose -f docker-compose.yml -f docker-compose.prod.yml pull control web
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-deps --wait control web
curl --fail http://127.0.0.1:8080/healthz
```

The PostgreSQL named volume is independent of application images. Confirm
readiness and replay one authenticated tenant-scoped request after rollback.
Do not remove the volume during a rollback.

### 6. Stop and restart

```bash
./scripts/deploy-staging.sh down
./scripts/deploy-staging.sh up
```

Stopping removes containers but preserves PostgreSQL data. The MacBook is not
treated as an always-on production host; Docker Desktop and the staging stack
must be started when needed.

## External HTTPS

HTTPS is optional for baseline local staging. If OIDC redirects, public
callbacks, or webhooks require HTTPS, use an approved access-controlled HTTPS
tunnel to the loopback web port and register its temporary callback URL. Keep
the tunnel outside the Compose stack, do not expose databases or internal
services, and keep TLS verification enabled. Shut the tunnel down when it is
not needed.

## Completion record

Record this without secret values:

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
