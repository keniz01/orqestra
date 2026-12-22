# Product Requirements — Next Session

**Status:** Draft
**As of:** 2026-12-18
**Inputs:** verified staging end-to-end run, DOM/UX inspection, functionality
stock-take
**Traceability:** `docs/ai-native-roadmap.md` (Phase 5 "Rebuild the product
experience" is the active decision gate)

## 0. Verified baseline (works today)

Staging (Docker on the MacBook, Keycloak harness, Temporal, MiniStack):

| Capability | Evidence |
|---|---|
| OIDC login (Keycloak) → Redis-backed opaque session | browser login, `/api/workflows` 200 |
| CSRF-protected goal submission from the SPA | POST accepted |
| Temporal workflow execution (server + worker) | `workflow.temporal.completed` |
| Deny-by-default OPA policy decision | `kernel.capability_decision allow`, tenant-bound input |
| Tenant-scoped read against tenant DB via Secrets Manager | `kernel.capability_executed allow` |
| Evidence-backed report + audit ledger + trace history | UI report, governance events |

The governed read path is real and demonstrable end-to-end on staging. What
remains is mostly real intelligence behind the probe (planner context, SQL
materialization, critic/replan), external integrations, and production
operations.

## 1. UX requirements

| ID | Requirement | Acceptance criteria | Prio |
|---|---|---|---|
| UX-1 | Evidence sections stack vertically so long citations/hashes render on one line | `.evidence-grid` single column; 64-char hash `li.scrollWidth == li.clientWidth` at 1600px and 500px viewports; no element overflows | P0 |
| UX-2 | Every workflow state has a distinct status chip | `.status-blocked` (amber), `.status-failed` (red), `.status-pending`/`running` (neutral/blue) defined; blocked chip no longer transparent | P0 |
| UX-3 | Result metric values never overflow their card | `.metrics dd { overflow-wrap: anywhere }`; long JSON value stays inside the card at 500px | P1 |
| UX-4 | Review outcome renders no stray blank line | Reason line rendered only when non-empty | P2 |

## 2. Product functionality requirements

### A. Make the experience real

| ID | Requirement | Notes / acceptance | Prio |
|---|---|---|---|
| F-1 | Replace the staging probe with goal-driven capability adapters | `_ServerOwnedQueryBuilder` currently runs `SELECT 1 AS governed_read FROM control_tasks LIMIT 1`; build typed read plans from catalog context instead | P0 |
| F-2 | Seed tenant catalog + memory so context assembly is non-trivial | Semantic catalog is empty in practice; a seeded fixture tenant proves policy-filtered context end-to-end | P0 |
| F-3 | Wire critic/replanner into production | `_review` returns a synthetic accepted critique today; bounded replanning is dead code | P0 |
| F-4 | Exercise the embedding-worker path | Needs Ollama; prove write → embedding job → worker → vector retrieval. **Verified 2026-12-21**: `scripts/test-live-postgres.sh` passes 72/72 including `test_embedding_worker_live.py` against local Ollama (`qwen3-embedding:4b`) | P1 |
| F-5 | Test a real model provider | `evals/read-workflows/test_live_provider.py` exists but is skipped in CI; needs a configured endpoint. **Chat provider verified 2026-12-21** against local Ollama (`Phi-3.5-mini-instruct`); the plan-provider case still needs `ORQESTRA_MODEL_ENDPOINT` | P1 |

### B. Governance and integration depth

| ID | Requirement | Notes | Prio |
|---|---|---|---|
| F-6 | Per-connector OPA action policies | Policy currently covers only the kernel read capability | P1 |
| F-7 | Additional connector families beyond PostgreSQL | Registered connector adapters | P1 |
| F-8 | Approval inbox UX + JIT approval flow | Approval plane exists server-side; no UI | P1 |
| F-9 | Agent identity / delegated capability tokens + MCP surface | Complete: tenant agent registry, signed delegation tokens, and an HTTP-hosted MCP endpoint (`POST /api/mcp`) executing through the kernel | P2 |
| F-10 | Audit UI/export and operational dashboards | Complete: tenant audit export plus Prometheus `/metrics`, alert rules, and a Grafana dashboard in `deploy/monitoring/` | P2 |
| F-11 | Capacity validation and backup/restore drills | Local staging 2026-12-21: `scripts/capacity_smoke.py` completed 8/8 concurrent governed reads (p50 2.05s, p95 2.07s); Temporal backup/restore drill matched row counts; control-DB drill runs in `test-staging-recovery.sh` | P2 |

### C. Security-plan phases still open

| ID | Requirement | Prio |
|---|---|---|
| F-12 | Phase 3: forced RLS on all remaining tenant-sensitive tables; dedicated read-only roles applied | Local staging 2026-12-21: live guard test enforces forced RLS + policy on every deployed table; tenant read-only role applied and smoke-tested; a restricted control-runtime role is blocked by `FOR UPDATE` on the append-only ledger | P1 |
| F-13 | Phase 4: consolidate to one governed query pipeline | Complete: both production entries share `connector_execution.execute_read_only_statement`, with parity tests in `tests/integration/test_query_pipeline_parity.py` | P1 |
| F-14 | Phases 7–8: production Presidio/OpenMetadata integration; production secret-manager client and adapter-specific network enforcement | P1 |
| F-15 | Phase 9: final sweep of unused policy/masking/audit modules | P2 |

### D. Operator-only (blocked on infrastructure, not code)

| ID | Item |
|---|---|
| F-16 | Keycloak/Authentik production IdP | Local staging 2026-12-22: two independent realms/issuers (`orqestra`→org-1, `orqestra-b`→org-2) with per-tenant clients, users, tenant/role claims, and signing-key rotation; federation tests verify each tenant against its own issuer and reject cross-issuer and mismatched-tenant tokens; production IdP deployment remains operator-owned |
| F-17 | AWS Secrets Manager real entries + rotation | Local staging 2026-12-21: `connectors/org-1/default` created in MiniStack with least-privilege reader; rotation evidence still emulated |
| F-18 | Per-tenant database roles | Local staging 2026-12-21: roles provisioned; read allowed, write denied, RLS bypass denied, missing context returns no rows |
| F-19 | Network egress policy | Allowlist documented in `docs/network-egress-allowlist.md`; `scripts/verify-egress-host.sh` renders and offline-validates the nftables ruleset and can apply/probe on a Linux host; enforcement evidence remains operator-owned |
| F-20 | WORM/Object Lock bucket | Local staging 2026-12-21: `docker-compose.wave2-worm.yml` (RustFS) enforces COMPLIANCE retention; delete, retention shortening, and overwrite denied; production bucket remains operator-owned; legal-hold administration enforces tenant prefix, admin roles, and audit, with live delete/shorten/deny tests (`scripts/verify-archive.sh`) |
| F-21 | Temporal production namespace/TLS/backup + dual-run window + cutover | Local staging 2026-12-21: server-authenticated TLS verified end-to-end (correct CA connects; plaintext, system trust store, and CA-without-TLS rejected), and the backup/restore drill matches row counts; the bounded dual-run window matched with no differences and the cutover to `temporal` reproduced the same query hash and rows; mutual TLS is verified through the nginx gRPC proxy (`scripts/test-temporal-mtls.sh`: no-cert rejected, valid/rotated accepted, expired and untrusted-CA rejected), native frontend client-auth is not viable with auto-setup, and production auth policy remains operator-owned |
| F-22 | Presidio/OpenMetadata production endpoints | Local staging 2026-12-21: live Presidio redaction verified (anonymizer payload fixed to the documented top-level `new_value`), cross-tenant denied; OpenMetadata overlay verified earlier |
| F-23 | Authenticated ZAP scan | Local staging 2026-12-21: `run-zap-baseline.sh` supports session injection; scan verified the session (HTTP 200) and crawled authenticated API routes; 0 failures/warnings |
| F-24 | Formal security sign-off | Packet ready for signature in `docs/security-signoff.md` |

### E. Documentation

| ID | Requirement | Prio |
|---|---|---|
| F-25 | Missing phase docs (roadmap 5–6, hardening-plan phase 6) | Done: `phase5-product-experience.md`, `phase6-enterprise-maturity.md`, `phase6-audit-evidence.md` | P2 |

## 3. Out of scope

- Writes/transformations (roadmap Phase 7).
- VPS / Kubernetes / remote deployment (ADR: staging-only Docker; see
  `docs/architecture-decision-record.md`).

## 4. Suggested next-session sequence

1. UX-1 → UX-4 as one small web PR (verified in the browser).
2. F-1 + F-2 together (probe becomes real; context becomes meaningful).
3. F-3 (critic/replan) with eval cases as the regression gate.
4. F-4/F-5 only when Ollama / a model endpoint is available.
5. F-12 → F-15 as separate security slices; operator items stay parked.
