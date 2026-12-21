# Phase 5 product experience

**Status:** In progress
**As of:** 2026-12-21
**Roadmap:** "Rebuild the product experience" in
[`ai-native-roadmap.md`](ai-native-roadmap.md)

Phase 5 replaces the SQL-first dashboard with a goal-oriented workspace while
keeping expert SQL as a capability-backed mode. The browser never sends SQL,
credentials, or connector details.

## Implemented

| Capability | Where |
|---|---|
| Goal workspace with suggested goals and plain-language input | `apps/experience-web/src/App.tsx` |
| Result view with values, citations, query hashes, confidence, critique, and trace id | `apps/experience-web/src/App.tsx` |
| Recent governed report history | `GET /api/workflows` (`packages/control_api/control_api/http.py`) |
| Approval inbox with approve/reject decisions | `apps/experience-web/src/Approvals.tsx`, `/api/approvals` |
| OIDC session, CSRF, and browser-origin policy | `packages/control_api/control_api/asgi.py`, `session_auth.py` |
| Evidence-backed reports persisted per tenant | `packages/governed_orchestrator/governed_orchestrator/report_store.py` |
| Tenant audit trail export (API + workspace download) | `GET /api/audit`, `apps/experience-web/src/App.tsx` |

## Partial

- **Policy explanations.** Every capability decision and denial is recorded in
  `governance_events`, but the workspace does not render a dedicated
  explanation view.
- **Plan and execution timeline.** The workspace renders a static workflow
  trace; it does not stream live step transitions.
- **Organizational memory.** Tenant-scoped memory exists and is used during
  context assembly, but there is no user-facing memory surface.

## Missing

- Saved workflows.
- Governed report exports (download/format selection).
- Expert SQL mode as a capability-backed mode.
- A dedicated approvals audit/report view.

## Exit criteria

Users can complete the primary analytical workflows without authoring SQL
while retaining expert control. The remaining items above are prerequisites
for that exit; see
[`product-requirements-next-session.md`](product-requirements-next-session.md)
for the current priority list.
