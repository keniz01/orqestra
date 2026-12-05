# Security Baseline Runtime Inventory

This inventory records the current production boundaries and the references
that Phase 0 must track before replacement work removes legacy paths.

| Boundary | Runtime references | Deployment/configuration references | Phase 0 status |
|---|---|---|---|
| Authentication | `packages/control_api/control_api/__init__.py` exports `OidcConfiguration` and `OidcPrincipalResolver`; `packages/control_api/control_api/server.py` constructs them; implementation is in `packages/control_api/control_api/oidc.py`. | `docker-compose.yml` provisions `ORQESTRA_OIDC_ISSUER_FILE`, `ORQESTRA_OIDC_AUDIENCE_FILE`, and `ORQESTRA_OIDC_JWKS_URL_FILE`. | Transitional exception tracked by #71. |
| Authorization | `packages/execution_kernel/execution_kernel/opa_policy_service.py` is the only production evaluator and calls OPA; `packages/control_api/control_api/server.py` constructs it directly. Test-only policy fixtures remain outside production packages. | `docker-compose.yml` runs the pinned OPA image and mounts `opa/policies` and `opa/data.json`; `.github/workflows/ci.yml` runs `scripts/test-opa.sh`. | Phase 2 production authorization cutover is complete: no in-process evaluator or generic production adapter remains. |
| Tenant/database binding | `packages/control_api/control_api/server.py` reads `ORQESTRA_TENANT_DATABASES` and creates server-owned bindings; PostgreSQL stores set transaction-local tenant context. | `docker-compose.yml` supplies the tenant mapping and control database DSN through secret files. | Required boundary is present; remaining table-level RLS work stays in Phases 3 and 5. |
| Audit evidence | `packages/control_api/control_api/audit.py` maps kernel events to governance events and delivers immutable evidence with S3 Object Lock; PostgreSQL persistence is in `packages/governed_orchestrator/governed_orchestrator/postgres_store.py`. PostgreSQL uses `pgaudit` for database-level evidence. | `ORQESTRA_CONTROL_DATABASE_DSN_FILE` and production `ORQESTRA_AUDIT_WORM_BUCKET` are required by Compose. | Phase 6 evidence boundary is complete; bucket Object Lock policy and retention are deployment prerequisites. |
| Readiness dependencies | `packages/control_api/control_api/server.py` requires tenant bindings, PostgreSQL readiness, and OPA health before `/readyz` succeeds; `packages/control_api/control_api/asgi.py` returns `503` when readiness fails. | `docker-compose.yml` orders `control` after healthy PostgreSQL and OPA services. | Phase 0 gate is complete for currently deployed dependencies. |
| SQLite/in-memory compatibility | SQLite adapters remain in `packages/**/sqlite_*.py` and in-memory stores remain in `packages/**/store.py`; package initializers no longer import SQLite adapters into production package loads. | No production Compose service uses these adapters. | Retained for tests/local development and tracked for Phase 9 cleanup under #73. |
| Redis sessions | No runtime session store or Redis service exists yet. | `docker-compose*.yml` defines no Redis service or session configuration. | Explicit Phase 1 exception tracked by #71; production OIDC/session cutover must add the dependency before removing this exception. |

Any new security-sensitive runtime or deployment reference must update this
inventory and the exception register in the same change.
