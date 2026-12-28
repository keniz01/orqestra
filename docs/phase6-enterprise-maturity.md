# Phase 6 enterprise and operational maturity

**Status:** Complete at the application boundary; operator items deferred
**As of:** 2026-12-21
**Roadmap:** "Enterprise and operational maturity" in
[`ai-native-roadmap.md`](ai-native-roadmap.md)

Phase 6 covers the enterprise identity, agent, integration, and operations
work required before a production launch decision.

## Implemented

| Capability | Where |
|---|---|
| OIDC authorization-code flow with opaque Redis sessions and CSRF | `packages/control_api/control_api/oidc_client.py`, `auth_flow.py`, `session_auth.py` |
| Just-in-time approvals with TTL, separation of duties, and an inbox | `packages/approval_plane`, `packages/control_api/control_api/approvals.py` |
| Capability delegation contracts and result budgets | `packages/execution_kernel/execution_kernel/contracts.py` |
| Registered connector families (PostgreSQL, MySQL, HTTP JSON) | `packages/connector_execution/connector_execution/registry.py` |
| Immutable external audit retention through an Object Lock sink | `packages/control_api/control_api/audit.py` |
| Model provider boundary (reference planner, HTTP typed plan, OpenAI-compatible chat) | `packages/read_workflows` |
| Per-tenant model/provider routing with fail-closed tenant coverage and per-route circuit breakers | `packages/control_api/control_api/model_routing.py`, `packages/read_workflows/read_workflows/planner.py` |
| SCIM 2.0 User provisioning with tenant-scoped bearer tokens and session revocation on deactivation | `packages/control_api/control_api/directory.py`, `migrations/006_directory.sql` |
| SAML brokering at the IdP, verified end-to-end by a local broker harness (the application remains OIDC-only) | `scripts/setup-local-saml-broker.sh`, `scripts/verify-saml-broker.py`, `docs/deployment.md` |
| Multi-source catalog context with fail-closed source-to-database resolution | `packages/read_workflows/read_workflows/catalog_reads.py`, `packages/control_api/control_api/server.py` |
| HTTP hosting of the MCP tool surface with bearer delegation auth and kernel execution | `packages/control_api/control_api/mcp_endpoint.py`, `packages/execution_kernel/execution_kernel/mcp.py` |
| Prompt-injection guardrails and deterministic evaluation harness | `packages/memory_service/memory_service/guardrail.py`, `evals/read-workflows` |
| Capacity smoke and backup/restore drills | `scripts/capacity_smoke.py`, `scripts/test-staging-recovery.sh` |
| Tenant audit export | `GET /api/audit`, `apps/experience-web/src/App.tsx` |
| Prometheus `/metrics`, alert rules, and a Grafana dashboard (deployment is operator-owned) | `packages/control_api/control_api/observability.py`, `deploy/monitoring/` |
| Agent identity, signed delegation tokens, and an MCP tool surface | `packages/execution_kernel/execution_kernel/delegation.py`, `mcp.py`, `migrations/005_agent_identities.sql` |
| Tenant workflow schedules over Temporal Schedules with run-scoped execution identities | `packages/control_api/control_api/schedules.py`, `schedule_temporal.py`, `migrations/007_workflow_schedules.sql` |
| Operational health agent (catalog freshness and audit-chain verification) on a schedule | `packages/control_api/control_api/operations.py`, `packages/temporal_workflows/temporal_workflows/workflow.py` |

## Partial

- **Enterprise identity.** SCIM Group provisioning and server-owned IdP
  claim-to-role mapping are implemented. Group membership is directory data and
  does not implicitly grant application roles; production IdP federation and
  claim configuration remain operator-owned.
- **Multi-source connectors.** PostgreSQL, MySQL, and HTTP JSON families are
  registered. MySQL has a live Docker-backed acceptance harness
  (`scripts/test-live-mysql.sh`) covering read-only execution, mutation
  rejection, and schema-grant tenant isolation; production endpoint acceptance
  remains open. MySQL has no row-level security, so its tenant isolation is
  least-privilege schema grants, not session policy.

## Missing

- Formal security sign-off (the packet is ready in
  [`security-signoff.md`](security-signoff.md)).

## Release gates

Every roadmap release gate is verified in local staging; production acceptance
of the operator items below remains open.

| Gate | Evidence |
|---|---|
| Tenant isolation tests pass | Forced-RLS guard over every deployed table, cross-tenant negative tests, and SCIM/schedule tenant-scoping tests |
| Policy failures remain fail-closed | OPA test suite, malformed/outage/timeout tests, deny-by-default Rego |
| No capability bypasses the execution kernel | Control workflows and the MCP endpoint both execute through `ExecutionKernel`; no direct database session in either path |
| Classification and retention are explicit | Catalog classifications, Presidio redaction boundary, Object Lock retention settings |
| Audit events are attributable and replayable | Hash-chained ledger, chain verification, and `scripts/verify-audit-evidence.py` read-back |
| Adversarial prompt-injection and tool-abuse tests pass | Deterministic guardrail evals and MCP delegation-denial tests |
| Resource budgets are enforced | Plan/workflow budgets, connector row/byte/time limits, request concurrency limits |
| Rollback and cancellation are verified | Temporal cancellation tests, `scripts/test-staging-recovery.sh`, digest-pinned rollback runbook |

## Deferred operator items

| Item | Why it is deferred |
|---|---|
| Production IdP and per-customer SAML federation | Identity infrastructure is operated outside this repository |
| Object Lock bucket in COMPLIANCE mode; certified archive and legal-hold ownership (legal-hold behavior verified locally) | Cloud/storage account ownership |
| Real AWS Secrets Manager entries and rotation automation | Account and secret ownership |
| Host-level network egress policy enforcement (Compose segment isolation verified locally) | Network/platform ownership |
| Temporal production namespace and certificate ownership (mutual TLS verified locally through a TLS proxy; dual-run window verified) | Production environment does not exist yet |
| Formal security sign-off and penetration test | Accountable owner decision; packet in [`security-signoff.md`](security-signoff.md) |

## Exit criteria

Production launch criteria are satisfied for the defined autonomy levels once
the deferred operator items above are accepted or completed. Application-boundary
work is complete, including per-connector OPA action policies and the registered
PostgreSQL, MySQL, and HTTP JSON connector families; see F-6 and F-7 in
[`product-requirements-next-session.md`](product-requirements-next-session.md)
for the implementation evidence.
