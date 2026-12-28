# Immediate Commercial Cleanup

**Status:** Planned naming cleanup; no file renames executed
**Last reviewed:** 2026-12-24

This record identifies repository names that expose historical implementation
phases, temporary environment codenames, or the superseded broad product
direction. The cleanup supports the commercial positioning documented in
[`commercial-product-vision.md`](commercial-product-vision.md).

Renames must be performed as one compatibility-aware change. Update scripts,
CI, documentation, Compose references, and operator instructions together.
Do not rename historical records under `docs/archive/`.

## Immediate rename set

| Current name | Proposed name | Reason |
|---|---|---|
| `docker-compose.wave2-secrets.yml` | `docker-compose.secrets.yml` | `wave2` is an internal rollout label |
| `docker-compose.wave2-temporal.yml` | `docker-compose.temporal.yml` | Same |
| `docker-compose.wave2-temporal-mtls.yml` | `docker-compose.temporal-mtls.yml` | Same |
| `docker-compose.wave2-presidio.yml` | `docker-compose.presidio.yml` | Same |
| `docker-compose.wave2-openmetadata.yml` | `docker-compose.openmetadata.yml` | Same |
| `docker-compose.wave2-worm.yml` | `docker-compose.audit-archive.yml` | Describes the product role rather than the rollout |
| `scripts/validate-wave2-compose.sh` | `scripts/validate-compose-overlays.sh` | Removes historical phase language |
| `docs/product-requirements-next-session.md` | `docs/product-backlog.md` | “Next session” is temporary and no longer meaningful |

The old names should be retained as short-lived compatibility wrappers or
redirect documentation if local operator workflows depend on them. New
documentation and scripts should use the proposed names.

## Secondary cleanup set

These names are environment-specific rather than product-facing:

| Current name | Proposed name |
|---|---|
| `docker-compose.web01.yml` | `docker-compose.staging-web.yml` |
| `scripts/deploy-web01.sh` | `scripts/deploy-staging-web.sh` |
| `scripts/validate-web01-compose.sh` | `scripts/validate-staging-web-compose.sh` |
| `scripts/run-zap-web01-authenticated.sh` | `scripts/run-zap-staging-authenticated.sh` |
| `scripts/web01-backup.sh` | `scripts/staging-backup.sh` |
| `scripts/web01-restore-drill.sh` | `scripts/staging-restore-drill.sh` |
| `scripts/web01-openbao-sync.sh` | `scripts/staging-openbao-sync.sh` |
| `docs/web01-staging.md` | `docs/staging-deployment.md` |

These should be renamed when the staging environment is no longer tied to a
host or deployment codename. If `web01` remains a real operator-owned hostname,
the current names may remain in private operational documentation.

## Names to preserve

The following names describe history or migration and should not be renamed
merely for branding:

- `docs/archive/*`;
- `scripts/export-legacy-workflow-state.py`;
- `docs/temporal-migration-design.md`;
- phase records that document completed implementation slices;
- security hardening records whose phase names are required for audit
  traceability.

Active security documents such as
`security-hardening-wave2-operations.md` and
`security-hardening-wave3-status.md` can be given neutral aliases later, but
their original names should remain available until the operational program is
closed.

## Product-direction naming

The `ai-native-*` documents are architectural records, not runtime product
names. They remain valid as historical and technical references. After
Cadroven is approved as the product name, consider neutral aliases:

- `ai-native-platform-index.md` → `platform-index.md`;
- `ai-native-platform-architecture.md` → `platform-architecture.md`;
- `ai-native-platform-assessment.md` → `platform-assessment.md`;
- `ai-native-capability-map.md` → `platform-capability-map.md`;
- `ai-native-roadmap.md` → `platform-implementation-roadmap.md`.

This is lower priority than removing `wave2`, `web01`, and
`next-session`, because those names directly affect operator usability and
commercial presentation.

## Execution order

1. Rename Compose overlays and update all scripts, CI, and deployment docs.
2. Rename the temporary backlog and update all links.
3. Decide whether `web01` is a permanent environment name; rename it if not.
4. Add neutral aliases for architecture documents only after the commercial
   product name is approved.
5. Preserve compatibility paths until the documented deprecation window ends.
