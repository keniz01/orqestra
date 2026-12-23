# Phase 5 product experience

**Status:** Core implementation and product-depth items complete at the application boundary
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
| Governed report export (JSON, CSV, Markdown) | `apps/experience-web/src/App.tsx`, `GET /api/workflows/{trace_id}/export` |
| Live plan and execution timeline (polling) | `apps/experience-web/src/PlanTimeline.tsx`, `useWorkflowTimeline.ts`, `GET /api/workflows/{trace_id}/timeline` |
| Evidence and provenance panel | `apps/experience-web/src/EvidencePanel.tsx`, report `evidence` and `plan_provenance` |
| Expert SQL as a capability-backed mode | `apps/experience-web/src/SqlWorkspace.tsx`, `POST /api/query` over the execution kernel |
| OIDC session, CSRF, and browser-origin policy | `packages/control_api/control_api/asgi.py`, `session_auth.py` |
| Evidence-backed reports persisted per tenant | `packages/governed_orchestrator/governed_orchestrator/report_store.py` |
| Tenant audit trail export (API + workspace download) | `GET /api/audit`, `apps/experience-web/src/App.tsx` |
| Dedicated approvals audit/report view | `apps/experience-web/src/ApprovalsAudit.tsx` |

## Notes and limits

- **Plan and execution timeline.** The workspace polls
  `GET /api/workflows/{trace_id}/timeline` every four seconds while the task is
  non-terminal and renders durable step status. Goal submission itself is
  synchronous, so live transitions are observable after a workflow is parked
  for approval (and for any future asynchronous submission), not during the
  blocking submit request.
- **Expert SQL.** Raw SQL is accepted only by `POST /api/query`, which runs the
  same execution kernel as the typed read workflow: read-only validation,
  tenant binding, OPA policy, masking, row and byte limits, read-only
  transaction, and kernel audit. The browser still never receives database
  credentials or connector details, and the typed planner continues to reject
  SQL in plan arguments.

The previously tracked UX fixes and governed-read intelligence slice are
implemented and covered by the frontend/Python validation suites. The
workspace now renders policy decisions and authorized tenant memory, but this
phase status does not claim live-provider, Docker-staging, or
production-operator acceptance.

## Missing

None at the application boundary.

## Exit criteria

Users can complete the primary analytical workflows without authoring SQL
while retaining expert control. The remaining items above are prerequisites
for that exit; see
[`product-requirements-next-session.md`](product-requirements-next-session.md)
for the current priority list.
