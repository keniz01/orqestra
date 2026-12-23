# Phase 5 product experience

**Status:** Core implementation complete; product-depth items remain
**As of:** 2026-12-23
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
| Saved governed workflows with pause/resume/delete controls | `apps/experience-web/src/Schedules.tsx`, `/api/schedules` |
| Governed report JSON export | `apps/experience-web/src/App.tsx` |
| OIDC session, CSRF, and browser-origin policy | `packages/control_api/control_api/asgi.py`, `session_auth.py` |
| Evidence-backed reports persisted per tenant | `packages/governed_orchestrator/governed_orchestrator/report_store.py` |
| Tenant audit trail export (API + workspace download) | `GET /api/audit`, `apps/experience-web/src/App.tsx` |

## Partial

- **Plan and execution timeline.** The workspace renders a static workflow
  trace; it does not stream live step transitions.

The previously tracked UX fixes and governed-read intelligence slice are
implemented and covered by the frontend/Python validation suites. The
workspace now renders policy decisions and authorized tenant memory, but this
phase status does not claim live-provider, Docker-staging, or
production-operator acceptance.

## Missing

- Governed report exports beyond JSON (download/format selection).
- Expert SQL mode as a capability-backed mode.
- A dedicated approvals audit/report view.

## Exit criteria

Users can complete the primary analytical workflows without authoring SQL
while retaining expert control. The remaining items above are prerequisites
for that exit; see
[`product-requirements-next-session.md`](product-requirements-next-session.md)
for the current priority list.
