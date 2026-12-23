from __future__ import annotations

import io
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from approval_plane import (
    ApprovalConflict,
    ApprovalDecision,
    ApprovalNotFound,
    ApprovalRequest,
    ApprovalScopeError,
    ApprovalStatus,
)
from control_api import ApprovalInboxControl, WsgiGovernedReadApplication
from control_api.service import TimelineStep, WorkflowTimeline
from execution_kernel import Principal
from governance import GovernanceEvent
from memory_service import (
    MemoryClassification,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    RetentionClass,
)
from read_workflows import ReadWorkflowReport, WorkflowResultState

EXPIRES_AT = datetime.now(timezone.utc) + timedelta(hours=1)


@dataclass
class Resolver:
    principal: Principal

    def resolve(self, environ):
        return self.principal


class Control:
    def __init__(self):
        self.report = ReadWorkflowReport(
            goal="compare monthly revenue",
            state=WorkflowResultState.COMPLETED,
            values={"amount": 42},
            citations=("warehouse:revenue",),
            query_hashes=("abc123",),
            confidence=0.9,
            trace_id="task-1",
        )

    def submit(self, principal, request):
        return type(
            "Response",
            (),
            {"trace_id": self.report.trace_id, "report": self.report},
        )()

    def report_for(self, principal, trace_id):
        return self.report if trace_id == self.report.trace_id else None

    def reports_for(self, principal, *, limit):
        return (self.report,)[:limit]

    def timeline_for(self, principal, trace_id):
        if trace_id != self.report.trace_id:
            return None
        return WorkflowTimeline(
            trace_id=self.report.trace_id,
            task_status="completed",
            version=2,
            steps=(
                TimelineStep(
                    step_id="step-1",
                    capability="catalog.search_semantic_metadata",
                    status="completed",
                    observed_at="2026-12-23T00:00:00+00:00",
                ),
            ),
            updated_at="2026-12-23T00:00:00+00:00",
            report_state=self.report.state.value,
        )

    def audit_events(self, principal, *, limit):
        return (
            GovernanceEvent(
                org_id=principal.org_id,
                event_type="workflow.started",
                actor_user_id=principal.user_id,
                decision="allow",
                reason="test event",
            ),
        )[:limit]

    def memory_records(self, principal, *, limit):
        return (
            MemoryRecord(
                org_id=principal.org_id,
                scope=MemoryScope.TENANT,
                scope_id=principal.org_id,
                content="Revenue is reported in USD.",
                classification=MemoryClassification.INTERNAL,
                retention=MemoryRetention(RetentionClass.STANDARD),
                provenance=MemoryProvenance(
                    source="test",
                    source_id="memory-1",
                    recorded_by="test",
                    reason="test context",
                ),
            ),
        )[:limit]

    def resume(self, principal, trace_id):
        if trace_id != self.report.trace_id:
            raise ValueError("Workflow is not waiting for approval.")
        return type(
            "Response",
            (),
            {"trace_id": self.report.trace_id, "report": self.report},
        )()


def call(app, method, path, payload=b"", headers=None):
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "CONTENT_LENGTH": str(len(payload)),
        "wsgi.input": io.BytesIO(payload),
    }
    environ.update(headers or {})
    responses = []
    body = app(
        environ,
        lambda status, headers: responses.append((status, headers)),
    )
    return responses[0], json.loads(b"".join(body))


def call_raw(app, method, path):
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path.split("?", 1)[0],
        "QUERY_STRING": path.split("?", 1)[1] if "?" in path else "",
        "CONTENT_LENGTH": "0",
        "wsgi.input": io.BytesIO(b""),
    }
    responses = []
    body = app(
        environ,
        lambda status, headers: responses.append((status, headers)),
    )
    return responses[0], b"".join(body)


def test_http_adapter_exports_reports_beyond_json():
    app = WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"viewer"}))),
    )

    csv_response, csv_body = call_raw(
        app, "GET", "/api/workflows/task-1/export?format=csv"
    )
    md_response, md_body = call_raw(
        app, "GET", "/api/workflows/task-1/export?format=markdown"
    )
    bad_response, _ = call_raw(
        app, "GET", "/api/workflows/task-1/export?format=pdf"
    )
    missing_response, _ = call_raw(
        app, "GET", "/api/workflows/task-2/export?format=csv"
    )

    assert csv_response[0] == "200 OK"
    assert ("Content-Type", "text/csv; charset=utf-8") in csv_response[1]
    assert (
        "Content-Disposition",
        'attachment; filename="task-1.csv"',
    ) in csv_response[1]
    assert b"report,goal,compare monthly revenue" in csv_body
    assert md_response[0] == "200 OK"
    assert md_body.startswith(b"# Governed read report")
    assert bad_response[0] == "400 Bad Request"
    assert missing_response[0] == "404 Not Found"


class ExpertQuery:
    def execute(self, principal, request):
        from control_api.expert_sql import ExpertQueryResponse

        if request.sql == "SELECT fail":
            raise PermissionError("denied")
        return ExpertQueryResponse(
            database_id=request.database_id,
            query_hash="abc123",
            rows=({"id": 1},),
            truncated=False,
            result_bytes=8,
        )


def test_http_adapter_runs_expert_query_through_configured_control():
    app = WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"viewer"}))),
        expert_query=ExpertQuery(),
    )

    ok, payload = call(
        app,
        "POST",
        "/api/query",
        json.dumps(
            {"database_id": "analytics", "sql": "SELECT id FROM orders"}
        ).encode(),
    )
    denied, _ = call(
        app,
        "POST",
        "/api/query",
        json.dumps({"database_id": "analytics", "sql": "SELECT fail"}).encode(),
    )
    invalid, _ = call(
        app,
        "POST",
        "/api/query",
        json.dumps(
            {
                "database_id": "analytics",
                "sql": "SELECT id FROM orders",
                "extra": 1,
            }
        ).encode(),
    )
    unconfigured = WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"viewer"}))),
    )
    missing, _ = call(
        unconfigured,
        "POST",
        "/api/query",
        json.dumps({"database_id": "analytics", "sql": "SELECT 1"}).encode(),
    )

    assert ok[0] == "200 OK"
    assert payload["result"]["rows"] == [{"id": 1}]
    assert payload["result"]["query_hash"] == "abc123"
    assert denied[0] == "403 Forbidden"
    assert invalid[0] == "400 Bad Request"
    assert missing[0] == "501 Not Implemented"


def pending_approval(version: int = 0) -> ApprovalRequest:
    return ApprovalRequest(
        approval_id="approval-1",
        org_id="org-1",
        task_id="task-1",
        capability="data.execute_read_query",
        requester_id="user-1",
        reason="restricted read",
        expires_at=EXPIRES_AT,
        version=version,
    )


class Approvals:
    def __init__(self) -> None:
        self.request = pending_approval()

    def list_pending(self, principal, *, limit=20):
        return (self.request,)[:limit]

    def decide(self, principal, approval_id, decision, *, expected_version):
        if approval_id != self.request.approval_id:
            raise ApprovalNotFound("Approval request was not found.")
        if expected_version != self.request.version:
            raise ApprovalConflict("Approval request version is stale.")
        if principal.user_id == self.request.requester_id:
            raise ApprovalScopeError("Requester cannot approve their own request.")
        status = (
            ApprovalStatus.APPROVED
            if decision is ApprovalDecision.APPROVE
            else ApprovalStatus.REJECTED
        )
        self.request = self.request.decided(status, principal.user_id)
        return self.request


def approval_app(approvals=None, user: str = "approver-1"):
    return WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal(user, "org-1", frozenset({"viewer"}))),
        approvals=approvals,
    )


def test_http_adapter_submits_goal_and_replays_report_without_client_identity():
    app = WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"viewer"}))),
    )

    submitted, payload = call(
        app,
        "POST",
        "/api/workflows",
        json.dumps({"goal": "compare monthly revenue"}).encode(),
    )
    replayed, replay_payload = call(app, "GET", "/api/workflows/task-1")

    assert submitted[0] == "200 OK"
    assert payload["trace_id"] == "task-1"
    assert replayed[0] == "200 OK"
    assert replay_payload["report"]["trace_id"] == "task-1"

    history_response, history_payload = call(app, "GET", "/api/workflows")
    assert history_response[0] == "200 OK"
    assert history_payload["reports"][0]["trace_id"] == "task-1"


def test_http_adapter_returns_workflow_timeline_and_hides_unknown_traces():
    app = WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"viewer"}))),
    )

    response, payload = call(app, "GET", "/api/workflows/task-1/timeline")
    missing, _ = call(app, "GET", "/api/workflows/task-2/timeline")

    assert response[0] == "200 OK"
    assert payload["timeline"]["trace_id"] == "task-1"
    assert payload["timeline"]["report_state"] == "completed"
    assert payload["timeline"]["steps"][0]["status"] == "completed"
    assert missing[0] == "404 Not Found"


def test_http_adapter_resumes_a_workflow_after_approval():
    app = WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"viewer"}))),
    )

    resumed, payload = call(app, "POST", "/api/workflows/task-1/resume")
    conflict, _ = call(app, "POST", "/api/workflows/task-2/resume")

    assert resumed[0] == "200 OK"
    assert payload["trace_id"] == "task-1"
    assert payload["report"]["state"] == "completed"
    assert conflict[0] == "409 Conflict"


def test_http_adapter_rejects_malformed_goal_body():
    app = WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"viewer"}))),
    )

    response, payload = call(app, "POST", "/api/workflows", b'{"goal":""}')

    assert response[0] == "400 Bad Request"
    assert payload["error"] == "Invalid request."


def test_http_adapter_preserves_safe_request_id_and_enforces_goal_limit():
    app = WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"viewer"}))),
        max_goal_chars=4,
    )

    response, payload = call(
        app,
        "POST",
        "/api/workflows",
        json.dumps({"goal": "too long"}).encode(),
        {"HTTP_X_REQUEST_ID": "request-123"},
    )

    assert response[0] == "400 Bad Request"
    assert payload["error"] == "Invalid request."
    assert ("X-Request-ID", "request-123") in response[1]
    assert app.metrics.snapshot()["requests"]["request:400"] == 1


def test_http_adapter_lists_pending_approvals():
    response, payload = call(approval_app(ApprovalInboxControl(Approvals())), "GET", "/api/approvals")

    assert response[0] == "200 OK"
    assert payload["approvals"][0]["approval_id"] == "approval-1"
    assert payload["approvals"][0]["status"] == "pending"
    assert payload["approvals"][0]["version"] == 0


def test_http_adapter_lists_tenant_memory_records():
    app = WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"viewer"}))),
    )

    response, payload = call(app, "GET", "/api/memory")

    assert response[0] == "200 OK"
    assert payload["memories"][0]["classification"] == "internal"
    assert payload["memories"][0]["content"] == "Revenue is reported in USD."


def test_http_adapter_records_an_approval_decision():
    response, payload = call(
        approval_app(ApprovalInboxControl(Approvals())),
        "POST",
        "/api/approvals/approval-1/decide",
        json.dumps({"decision": "approve", "version": 0}).encode(),
    )

    assert response[0] == "200 OK"
    assert payload["approval"]["status"] == "approved"
    assert payload["approval"]["approver_id"] == "approver-1"
    assert payload["approval"]["version"] == 1


def test_http_adapter_maps_approval_failures_to_status_codes():
    app = approval_app(ApprovalInboxControl(Approvals()))
    stale, _ = call(
        app,
        "POST",
        "/api/approvals/approval-1/decide",
        json.dumps({"decision": "approve", "version": 9}).encode(),
    )
    missing, _ = call(
        app,
        "POST",
        "/api/approvals/approval-9/decide",
        json.dumps({"decision": "approve", "version": 0}).encode(),
    )
    self_approval, _ = call(
        approval_app(ApprovalInboxControl(Approvals()), user="user-1"),
        "POST",
        "/api/approvals/approval-1/decide",
        json.dumps({"decision": "approve", "version": 0}).encode(),
    )
    malformed, _ = call(
        app,
        "POST",
        "/api/approvals/approval-1/decide",
        b'{"decision":"maybe"}',
    )

    assert stale[0] == "409 Conflict"
    assert missing[0] == "404 Not Found"
    assert self_approval[0] == "403 Forbidden"
    assert malformed[0] == "400 Bad Request"


def test_http_adapter_reports_unconfigured_approval_inbox():
    list_response, _ = call(approval_app(), "GET", "/api/approvals")
    decide_response, _ = call(
        approval_app(),
        "POST",
        "/api/approvals/approval-1/decide",
        json.dumps({"decision": "approve", "version": 0}).encode(),
    )

    assert list_response[0] == "501 Not Implemented"
    assert decide_response[0] == "501 Not Implemented"


def test_audit_export_returns_tenant_events():
    app = WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"viewer"}))),
    )

    response, payload = call(app, "GET", "/api/audit", headers={"QUERY_STRING": "limit=10"})

    assert response[0] == "200 OK"
    assert [event["event_type"] for event in payload["events"]] == [
        "workflow.started"
    ]
    assert payload["events"][0]["org_id"] == "org-1"


def test_audit_export_rejects_an_invalid_limit():
    app = WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"viewer"}))),
    )

    response, payload = call(app, "GET", "/api/audit", headers={"QUERY_STRING": "limit=nope"})

    assert response[0] == "400 Bad Request"
    assert payload == {"error": "Invalid request."}


class Schedules:
    def __init__(self) -> None:
        from datetime import datetime, timezone

        from control_api.schedules import ScheduleKind, WorkflowSchedule
        from read_workflows import ReadPlanStep

        self.kind = ScheduleKind
        self.items = [
            WorkflowSchedule(
                schedule_id="sched-1",
                org_id="org-1",
                owner_user_id="user-1",
                owner_roles=frozenset({"admin"}),
                kind=ScheduleKind.GOVERNED_READ,
                goal="monthly revenue",
                steps=(ReadPlanStep("read", "data.plan_read_query"),),
                cron="*/5 * * * *",
                time_zone="UTC",
                enabled=True,
                version=1,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
        ]

    def list(self, principal, *, limit=20):
        return tuple(self.items)[:limit]

    def create(self, principal, request):
        self.request = request
        return self.items[0]

    def set_enabled(self, principal, schedule_id, enabled, *, expected_version):
        from dataclasses import replace

        current = self.items[0]
        updated = replace(
            current, enabled=enabled, version=current.version + 1
        )
        self.items[0] = updated
        return updated

    def delete(self, principal, schedule_id):
        self.deleted = schedule_id


def schedule_app(schedules=None):
    return WsgiGovernedReadApplication(
        Control(),
        Resolver(Principal("user-1", "org-1", frozenset({"admin"}))),
        schedules=schedules,
    )


def test_http_schedule_routes_are_tenant_scoped():
    schedules = Schedules()
    app = schedule_app(schedules)

    response, payload = call(app, "GET", "/api/schedules")
    assert response[0] == "200 OK"
    assert payload["schedules"][0]["schedule_id"] == "sched-1"

    response, payload = call(
        app,
        "POST",
        "/api/schedules",
        json.dumps(
            {"kind": "governed_read", "goal": "monthly revenue", "cron": "*/5 * * * *"}
        ).encode(),
    )
    assert response[0] == "201 Created"
    assert schedules.request.kind is schedules.kind.GOVERNED_READ
    assert payload["schedule"]["steps"][0]["capability"] == "data.plan_read_query"

    response, payload = call(
        app,
        "POST",
        "/api/schedules/sched-1/pause",
        json.dumps({"version": 1}).encode(),
    )
    assert response[0] == "200 OK"
    assert payload["schedule"]["enabled"] is False

    response, _ = call(app, "DELETE", "/api/schedules/sched-1")
    assert response[0] == "200 OK"
    assert schedules.deleted == "sched-1"


def test_http_schedule_routes_validate_payloads_and_configuration():
    app = schedule_app(Schedules())

    response, _ = call(
        app,
        "POST",
        "/api/schedules",
        json.dumps({"cron": "not a cron", "unknown": True}).encode(),
    )
    assert response[0] == "400 Bad Request"

    unconfigured = schedule_app()
    response, payload = call(unconfigured, "GET", "/api/schedules")
    assert response[0] == "501 Not Implemented"
    assert payload["error"] == "Schedules are not configured."
