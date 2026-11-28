# Deployment and rollback

The Compose stack requires provisioned secret files; no secret values belong in
the repository. Copy `.env.example` to an operator-managed environment file and
set the four `*_FILE` paths to files readable by the deployment user:

```bash
export ORQESTRA_IMAGE_REGISTRY=ghcr.io/keniz01/orqestra
export ORQESTRA_IMAGE_TAG=v0.1.0
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --wait
```

The deployment uses the control and web images tagged by the immutable release
tag. Validate the rendered configuration before starting services:

```bash
./scripts/validate-compose.sh
docker compose -f docker-compose.yml -f docker-compose.prod.yml config --quiet
```

To roll back, set `ORQESTRA_IMAGE_TAG` to a previously validated release tag
and recreate only the application services:

```bash
export ORQESTRA_IMAGE_TAG=v0.0.9
docker compose -f docker-compose.yml -f docker-compose.prod.yml pull control web
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-deps control web
```

PostgreSQL data is kept in the named volume and is not changed by an
application-image rollback. A release is not production-ready until the CI
workflow, Compose smoke test, live PostgreSQL test, health checks, and rollback
procedure have all been exercised in the target environment.

## Staging recovery evidence

Run the local recovery gate before staging promotion:

```bash
./scripts/test-staging-recovery.sh
```

The gate builds immutable control and web image tags, verifies PostgreSQL state
survives a restart, dumps and restores the control database, and runs the
provider failure, cancellation, lease, tenant-isolation, and live PostgreSQL
checks. Record the image tag, workflow URL, test output, backup artifact
checksum, and rollback result in the release evidence store.

In staging, inject the provisioned Auth0, tenant database, model-provider, and
control-plane DSN secret files, then deploy only an immutable tag:

```bash
export ORQESTRA_IMAGE_TAG="$RELEASE_TAG"
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --wait
curl --fail http://127.0.0.1:8000/healthz
curl --fail http://127.0.0.1:8000/readyz
```

Exercise rollback by setting `ORQESTRA_IMAGE_TAG` to the prior validated tag,
recreating `control` and `web`, and repeating both probes and one authenticated
tenant-scoped report replay. Do not mark the release complete unless the
immutable tag, restart recovery, backup restore, tenant isolation, and rollback
results are all recorded.
