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
   ownership results before removing legacy workflow tables.
7. **Presidio/OpenMetadata:** provision OpenMetadata's external PostgreSQL and
   ingestion endpoints. Local Compose provides OpenSearch; production should
   use an authenticated, TLS-protected OpenSearch/Elasticsearch service.
   Verify that Presidio redacts tenant-scoped sensitive fields before metadata
   submission. Record classification, lineage, retention, deletion, and
   failed-integration evidence.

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

## Evidence required before deletion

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
