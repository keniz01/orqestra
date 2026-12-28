# web01 production-like staging

web01 is a Linux staging host, not a production boundary. It runs the base
stack plus Keycloak, Temporal/mTLS, Presidio, OpenMetadata, RustFS WORM
storage, Caddy, OpenBao, and the monitoring stack. The MiniStack overlay is
for local development only and must not be enabled by the web01 deployment.

## Provisioning contract

Before deployment, the operator owns:

1. Private name resolution for `ORQESTRA_APP_HOSTNAME` and
   `ORQESTRA_ID_HOSTNAME`, using internal DNS, dnsmasq/CoreDNS, or managed
   `/etc/hosts` entries. The default names are
   `orqestra-staging.test` and `id.orqestra-staging.test`.
2. Host firewall policy allowing only SSH from the administration allowlist and
   TCP 80/443 from the intended staging clients. Docker-published database,
   Temporal, Keycloak, OpenBao, and monitoring ports remain loopback/internal.
3. OpenBao TLS certificates, CA trust, initialization/unseal/recovery keys,
   and a policy granting the Orqestra runtime only the required secret path.
4. An OpenBao KV record at `WEB01_OPENBAO_SECRET_PATH` containing the fields
   consumed by `scripts/web01-openbao-sync.sh`. The script writes only
   short-lived Docker secret files under `WEB01_SECRET_DIR`; it never prints
   values.
5. Immutable, off-host backup storage with Object Lock/compliance retention,
   an age recipient, and an operator-owned recovery identity.
6. Install Caddy's internal root CA from its protected data volume on each
   staging client that must access HTTPS. Public DNS and ACME are intentionally
   deferred until a controlled domain exists.
7. Pinned image references by digest in `.web01/web01.env`. The example file
   intentionally contains placeholders and is not deployable.

## Deployment

```bash
./scripts/validate-web01-compose.sh
./scripts/deploy-web01.sh openbao
# Initialize and unseal OpenBao using the operator-owned recovery procedure.
./scripts/web01-openbao-sync.sh
./scripts/deploy-web01.sh up --control-replicas 2 --web-replicas 2
```

`deploy-web01.sh` fails on non-Linux hosts, validates every overlay, waits for
Compose health checks, and probes the HTTPS application endpoint. It does not
initialize OpenBao or accept a digest-less image. The operator must complete
OpenBao initialization and unseal/recovery evidence before the first deployment.
The replica counts are passed to Docker Compose with `--scale`; do not use
`deploy.replicas` with ordinary Compose. Caddy is the only host-published
service, while Docker DNS distributes requests across the control and web
replicas.
The deployment script extracts Caddy's generated internal root CA from the
volume, writes it to `WEB01_CADDY_CA_FILE`, and uses it for the local health
probe. The certificate is public trust material, but the path should still be
owned by the staging operator and excluded from unrelated writable locations.

## Authenticated ZAP

Create a dedicated, non-production Keycloak user and tenant with no privileged
roles. Store its password in a mode-0600 file outside Git and run:

```bash
ZAP_TARGET_URL=https://orqestra-staging.test \
ZAP_STAGING_HOSTNAME=orqestra-staging.test \
ZAP_CA_CERT_FILE=/srv/orqestra/certs/caddy-root.crt \
ZAP_AUTH_USER=zap-staging \
ZAP_AUTH_PASSWORD_FILE=/srv/orqestra/zap/password \
./scripts/run-zap-web01-authenticated.sh
```

The script rejects HTTP targets, checks that the session is accepted by the
application, injects only the resulting opaque session cookie, and writes
reports to the configured report directory. For private staging scans, it
imports the Caddy root CA into a throwaway ZAP truststore and maps
`ZAP_STAGING_HOSTNAME` to the web01 host gateway so host-managed `/etc/hosts`
entries also work inside the container. Never point it at production or use a
customer identity.

## Backup and restore evidence

```bash
./scripts/web01-backup.sh
WEB01_BACKUP_ARCHIVE=/srv/orqestra/backups/<stamp>.tar.gz.age \
WEB01_BACKUP_AGE_IDENTITY_FILE=/srv/orqestra/backup/restore-key.txt \
WEB01_RESTORE_DIR=/srv/orqestra/restore-drill/<stamp> \
./scripts/web01-restore-drill.sh
```

The backup includes control PostgreSQL, Temporal PostgreSQL when present, and
an OpenBao Raft snapshot. It is encrypted before upload and must be copied to
an off-host immutable destination. Restore drills verify checksums; they do not
overwrite the live stack.

## Monitoring and failure drills

Prometheus scrapes the control metrics endpoint and node-exporter.
Grafana is loopback-only by default and must be placed behind an authenticated
administrative path if remote access is required. Alert rules are in
`deploy/monitoring/prometheus-rules.yml`; operators must configure alert
routing, certificate-expiry alerts, backup freshness alerts, OpenBao seal
alerts, and an on-call destination before accepting web01.

Required evidence includes an HTTPS certificate renewal check, an OpenBao
restart/unseal recovery, a failed backup alert, a restore drill, a control
readiness failure alert, and a rollback to the previous immutable image set.

## Remaining production gates

This deployment does not provide HA, a customer-managed IdP/MFA, a certified
archive, independent penetration-test sign-off, or a second failure domain.
Those remain explicit production-promotion requirements.
