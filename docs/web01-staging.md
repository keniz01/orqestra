# web01 production-like staging

web01 is a Linux staging host, not a production boundary. It runs the base
stack plus Keycloak, Temporal/mTLS, Presidio, OpenMetadata, RustFS WORM
storage, Caddy, OpenBao, and the monitoring stack. The MiniStack overlay is
for local development only and must not be enabled by the web01 deployment.

## Provisioning contract

Before deployment, the operator owns:

1. DNS records for `ORQESTRA_APP_HOSTNAME` and `ORQESTRA_ID_HOSTNAME`, both
   resolving to web01.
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
6. Pinned image references by digest in `.web01/web01.env`. The example file
   intentionally contains placeholders and is not deployable.

## Deployment

```bash
./scripts/validate-web01-compose.sh
./scripts/deploy-web01.sh openbao
# Initialize and unseal OpenBao using the operator-owned recovery procedure.
./scripts/web01-openbao-sync.sh
./scripts/deploy-web01.sh up
```

`deploy-web01.sh` fails on non-Linux hosts, validates every overlay, waits for
Compose health checks, and probes the HTTPS application endpoint. It does not
initialize OpenBao or accept a digest-less image. The operator must complete
OpenBao initialization and unseal/recovery evidence before the first deployment.

## Authenticated ZAP

Create a dedicated, non-production Keycloak user and tenant with no privileged
roles. Store its password in a mode-0600 file outside Git and run:

```bash
ZAP_TARGET_URL=https://app.staging.example.com \
ZAP_STAGING_HOSTNAME=app.staging.example.com \
ZAP_AUTH_USER=zap-staging \
ZAP_AUTH_PASSWORD_FILE=/srv/orqestra/zap/password \
./scripts/run-zap-web01-authenticated.sh
```

The script rejects HTTP targets, checks that the session is accepted by the
application, injects only the resulting opaque session cookie, and writes
reports to the configured report directory. Never point it at production or
use a customer identity.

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
