# Network egress allowlist

**Status:** Operator-owned baseline
**As of:** 2026-12-21
**Related:** `docs/security-hardening-wave2-operations.md` (operator action 4),
`docs/product-requirements-next-session.md` (F-19),
`docker-compose.yml`, `.env.example`

The platform is deny-by-default: every outbound destination is a named,
server-owned dependency. Tenant database targets come from the deployment-owned
`tenant_databases.json` plus secret references; no user input can select a host,
and connectors never fetch arbitrary URLs.

This document is the allowlist an operator hands to the network-policy owner.
It does not claim enforcement: enforcement evidence (policy applied, a denied
connection observed) must be produced by the deploying platform.

## Production egress allowlist

| Source | Destination | Port / protocol | Purpose |
|---|---|---|---|
| control, web (callback), temporal-worker | OIDC issuer (`ORQESTRA_OIDC_ISSUER_FILE`) | 443 HTTPS | Discovery, token exchange, JWKS |
| control, temporal-worker, embedding-worker | Control PostgreSQL (`control_database_dsn`) | 5432 TLS | Durable control-plane state |
| control, web | Session Redis (`ORQESTRA_SESSION_REDIS_URL`) | 6379 TLS | Opaque sessions |
| control, temporal-worker | OPA (`ORQESTRA_OPA_URL`) | 8181 HTTPS | Authorization decisions |
| control, temporal-worker | Temporal frontend (`ORQESTRA_TEMPORAL_ADDRESS`) | 7233 TLS | Workflow dispatch |
| temporal server | Temporal PostgreSQL | 5432 TLS | Workflow persistence |
| control, temporal-worker | Tenant databases (`tenant_databases.json` targets) | 5432 TLS | Governed reads only |
| control, temporal-worker | AWS Secrets Manager (`AWS_ENDPOINT_URL`) | 443 HTTPS | Connector credentials |
| control, temporal-worker | S3 Object Lock endpoint (`ORQESTRA_AUDIT_WORM_ENDPOINT`) | 443 HTTPS | Immutable audit evidence |
| control, temporal-worker | Model endpoint (`ORQESTRA_MODEL_ENDPOINT`) | 443 HTTPS | Typed plan generation |
| control, embedding-worker | Embedding endpoint (`ORQESTRA_EMBEDDING_ENDPOINT`) | 443 HTTPS | Embeddings |
| control, temporal-worker | Presidio analyzer / anonymizer | 443 HTTPS | PII redaction before governance submission |
| control, temporal-worker | OpenMetadata ingestion API (`ORQESTRA_OPENMETADATA_ENDPOINT`) | 443 HTTPS | Catalog submission |
| OpenMetadata server | Metadata PostgreSQL, OpenSearch/Elasticsearch | 5432 TLS, 9200 TLS | Catalog storage |
| web | control API | 8000 | SPA/API proxy (no external egress) |
| OPA, postgres, redis | none | — | No outbound dependencies |

Deployment-specific additions (SMTP for IdP, backup targets, log/metric
shippers, image registries) must be added to this table before they are allowed.

## Local staging mapping

Local staging runs every dependency in Docker on one host. The Compose
networks (`frontend`, `backend` internal, `governance` internal, `opa`, etc.)
provide segmentation; `docs/deployment.md` lists the published loopback ports.
Docker Desktop cannot enforce a host-level egress policy, so local staging does
not produce F-19 enforcement evidence. `scripts/test-network-egress.sh` does
verify deny-by-default between Compose segments: the frontend segment cannot
reach PostgreSQL or Temporal, while the backend segment reaches PostgreSQL and
the Temporal API segment reaches Temporal.

The WORM store overlay (`docker-compose.wave2-worm.yml`) is attached to the
internal `backend` network only and publishes no host ports.

## Enforcement guidance

1. Implement the table as platform network policy (security groups, egress
   gateway, or Kubernetes NetworkPolicy plus a DNS policy), default deny.
2. Restrict DNS resolution to the allowlisted names.
3. Produce evidence: policy configuration, plus a connection attempt from each
   workload to a non-allowlisted host that is refused or times out.
4. Re-review the allowlist whenever a dependency is added to
   `docker-compose.yml` or `.env.example`.

`scripts/verify-egress-host.sh --allow HOST:PORT ...` renders the nftables
ruleset for the allowlisted destinations and validates it offline with
`nft -c`. With `--apply` on a Linux host it installs default-deny egress,
probes every allowed destination plus a documentation-address deny probe, and
flushes the table on exit unless `--keep` is passed. On macOS it prints the
generated ruleset and a pf equivalent for local checks only.

## Ownership

| Role | Owner |
|---|---|
| Allowlist content | Platform engineering |
| Policy enforcement | Deploying infrastructure owner |
| Evidence retention | Security owner |
