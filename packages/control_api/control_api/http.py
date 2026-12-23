"""Small WSGI adapter for the transport-neutral governed read boundary."""

from __future__ import annotations

import json
import logging
from time import monotonic
from collections.abc import Callable, Iterable
from typing import Protocol
from urllib.parse import parse_qs

from execution_kernel import Principal

from .approvals import ApprovalInboxControl
from .service import GovernedReadControl, GoalRequest
from approval_plane import (
    ApprovalConflict,
    ApprovalNotFound,
    ApprovalRequest,
    ApprovalScopeError,
)
from read_workflows import ReadWorkflowReport
from .observability import RequestMetrics, request_id
from .schedules import (
    ScheduleConflict,
    ScheduleKind,
    ScheduleNotFound,
    ScheduleRequest,
    ScheduleService,
    WorkflowSchedule,
)

_LOGGER = logging.getLogger(__name__)


class PrincipalResolver(Protocol):
    """Resolve a trusted principal from an authenticated request."""

    def resolve(self, environ: dict[str, object]) -> Principal:
        """Return the server-validated principal or raise PermissionError."""


class WsgiGovernedReadApplication:
    """Expose goal submission and report replay without trusting request headers."""

    def __init__(
        self,
        control: GovernedReadControl,
        principal_resolver: PrincipalResolver,
        *,
        approvals: ApprovalInboxControl | None = None,
        schedules: ScheduleService | None = None,
        max_body_bytes: int = 16_384,
        max_goal_chars: int = 2_000,
        metrics: RequestMetrics | None = None,
    ) -> None:
        if max_body_bytes < 1 or max_goal_chars < 1:
            raise ValueError("request limits must be positive")
        self._control = control
        self._principal_resolver = principal_resolver
        self._approvals = approvals
        self._schedules = schedules
        self._max_body_bytes = max_body_bytes
        self._max_goal_chars = max_goal_chars
        self.metrics = metrics or RequestMetrics()

    def __call__(
        self,
        environ: dict[str, object],
        start_response: Callable[[str, list[tuple[str, str]]], object],
    ) -> Iterable[bytes]:
        current_request_id = request_id(environ)
        environ["ORQESTRA_REQUEST_ID"] = current_request_id
        started = monotonic()
        try:
            principal = self._principal_resolver.resolve(environ)
        except PermissionError:
            _LOGGER.info(
                "request_rejected",
                extra={"request_id": current_request_id, "reason": "authentication"},
            )
            return self._response(
                start_response,
                "401 Unauthorized",
                {"error": "Authentication required."},
                current_request_id,
                started,
            )

        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", ""))
        if method == "GET" and path == "/api/approvals":
            if self._approvals is None:
                return self._response(
                    start_response,
                    "501 Not Implemented",
                    {"error": "Approval inbox is not configured."},
                    current_request_id,
                    started,
                )
            try:
                limit = int(
                    parse_qs(str(environ.get("QUERY_STRING", "")))
                    .get("limit", ["20"])[0]
                )
                pending = self._approvals.pending(principal, limit=limit)
            except (TypeError, ValueError):
                return self._response(
                    start_response,
                    "400 Bad Request",
                    {"error": "Invalid request."},
                    current_request_id,
                    started,
                )
            return self._response(
                start_response,
                "200 OK",
                {"approvals": [_approval_json(item) for item in pending]},
                current_request_id,
                started,
            )
        if (
            method == "POST"
            and path.startswith("/api/approvals/")
            and path.endswith("/decide")
        ):
            approval_id = path.removeprefix("/api/approvals/").removesuffix(
                "/decide"
            )
            if self._approvals is None:
                return self._response(
                    start_response,
                    "501 Not Implemented",
                    {"error": "Approval inbox is not configured."},
                    current_request_id,
                    started,
                )
            try:
                body = _read_json(environ, max_body_bytes=self._max_body_bytes)
                approval = self._approvals.decide(
                    principal,
                    approval_id,
                    body["decision"],  # type: ignore[arg-type]
                    expected_version=body["version"],  # type: ignore[arg-type]
                )
            except ApprovalNotFound:
                return self._response(
                    start_response,
                    "404 Not Found",
                    {"error": "Approval not found."},
                    current_request_id,
                    started,
                )
            except ApprovalScopeError:
                return self._response(
                    start_response,
                    "403 Forbidden",
                    {"error": "Request not authorized."},
                    current_request_id,
                    started,
                )
            except ApprovalConflict:
                return self._response(
                    start_response,
                    "409 Conflict",
                    {"error": "Approval request changed; reload and retry."},
                    current_request_id,
                    started,
                )
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                return self._response(
                    start_response,
                    "400 Bad Request",
                    {"error": "Invalid request."},
                    current_request_id,
                    started,
                )
            except RuntimeError:
                return self._response(
                    start_response,
                    "501 Not Implemented",
                    {"error": "Approval inbox is not configured."},
                    current_request_id,
                    started,
                )
            return self._response(
                start_response,
                "200 OK",
                {"approval": _approval_json(approval)},
                current_request_id,
                started,
            )
        if method == "POST" and path == "/api/workflows":
            return self._submit(
                environ,
                principal,
                start_response,
                started=started,
            )
        if method == "GET" and path == "/api/workflows":
            try:
                limit = int(parse_qs(str(environ.get("QUERY_STRING", ""))).get(
                    "limit", ["20"]
                )[0])
                reports = self._control.reports_for(principal, limit=limit)
            except (TypeError, ValueError):
                return self._response(
                    start_response,
                    "400 Bad Request",
                    {"error": "Invalid request."},
                    current_request_id,
                    started,
                )
            return self._response(
                start_response,
                "200 OK",
                {"reports": _reports_json(reports)},
                current_request_id,
                started,
            )
        if method == "GET" and path == "/api/audit":
            try:
                limit = int(parse_qs(str(environ.get("QUERY_STRING", ""))).get(
                    "limit", ["100"]
                )[0])
                events = self._control.audit_events(principal, limit=limit)
            except (TypeError, ValueError):
                return self._response(
                    start_response,
                    "400 Bad Request",
                    {"error": "Invalid request."},
                    current_request_id,
                    started,
                )
            except RuntimeError:
                return self._response(
                    start_response,
                    "501 Not Implemented",
                    {"error": "Audit export is not configured."},
                    current_request_id,
                    started,
                )
            return self._response(
                start_response,
                "200 OK",
                {"events": [_audit_json(event) for event in events]},
                current_request_id,
                started,
            )
        if method == "GET" and path == "/api/memory":
            try:
                limit = int(parse_qs(str(environ.get("QUERY_STRING", ""))).get(
                    "limit", ["100"]
                )[0])
                records = self._control.memory_records(principal, limit=limit)
            except (TypeError, ValueError):
                return self._response(
                    start_response,
                    "400 Bad Request",
                    {"error": "Invalid request."},
                    current_request_id,
                    started,
                )
            except RuntimeError:
                return self._response(
                    start_response,
                    "501 Not Implemented",
                    {"error": "Memory surface is not configured."},
                    current_request_id,
                    started,
                )
            return self._response(
                start_response,
                "200 OK",
                {"memories": [_memory_json(record) for record in records]},
                current_request_id,
                started,
            )
        if method == "POST" and path.startswith("/api/workflows/") and path.endswith("/cancel"):
            trace_id = path.removeprefix("/api/workflows/").removesuffix("/cancel")
            try:
                self._control.cancel(principal, trace_id)
            except LookupError:
                return self._response(
                    start_response,
                    "404 Not Found",
                    {"error": "Report not found."},
                    current_request_id,
                    started,
                )
            except (PermissionError, ValueError):
                return self._response(
                    start_response,
                    "403 Forbidden",
                    {"error": "Request not authorized."},
                    current_request_id,
                    started,
                )
            except RuntimeError:
                return self._response(
                    start_response,
                    "501 Not Implemented",
                    {"error": "Cancellation is not configured."},
                    current_request_id,
                    started,
                )
            return self._response(
                start_response,
                "202 Accepted",
                {"status": "cancellation_requested", "trace_id": trace_id.strip()},
                current_request_id,
                started,
            )
        if (
            method == "POST"
            and path.startswith("/api/workflows/")
            and path.endswith("/resume")
        ):
            trace_id = path.removeprefix("/api/workflows/").removesuffix(
                "/resume"
            )
            try:
                response = self._control.resume(principal, trace_id)
            except LookupError:
                return self._response(
                    start_response,
                    "404 Not Found",
                    {"error": "Report not found."},
                    current_request_id,
                    started,
                )
            except PermissionError:
                return self._response(
                    start_response,
                    "403 Forbidden",
                    {"error": "Request not authorized."},
                    current_request_id,
                    started,
                )
            except ValueError:
                return self._response(
                    start_response,
                    "409 Conflict",
                    {"error": "Workflow is not waiting for approval."},
                    current_request_id,
                    started,
                )
            except RuntimeError:
                return self._response(
                    start_response,
                    "501 Not Implemented",
                    {"error": "Approval resume is not configured."},
                    current_request_id,
                    started,
                )
            return self._response(
                start_response,
                "200 OK",
                {
                    "trace_id": response.trace_id,
                    "report": _report_json(response.report),
                },
                current_request_id,
                started,
            )
        if method == "GET" and path.startswith("/api/workflows/"):
            trace_id = path.removeprefix("/api/workflows/")
            try:
                report = self._control.report_for(principal, trace_id)
            except (PermissionError, ValueError) as exc:
                _LOGGER.info("Report request rejected: %s", exc)
                return self._response(
                    start_response,
                    "404 Not Found",
                    {"error": "Report not found."},
                    current_request_id,
                    started,
                )
            if report is None:
                return self._response(
                    start_response,
                    "404 Not Found",
                    {"error": "Report not found."},
                    current_request_id,
                    started,
                )
            return self._response(
                start_response,
                "200 OK",
                {"report": _report_json(report)},
                current_request_id,
                started,
            )
        if path.startswith("/api/schedules"):
            return self._schedules_route(
                environ,
                principal,
                start_response,
                method=method,
                path=path,
                started=started,
            )
        return self._response(
            start_response,
            "404 Not Found",
            {"error": "Not found."},
            current_request_id,
            started,
        )

    def _schedules_route(
        self,
        environ: dict[str, object],
        principal: Principal,
        start_response: Callable[[str, list[tuple[str, str]]], object],
        *,
        method: str,
        path: str,
        started: float,
    ) -> Iterable[bytes]:
        request_id_value = str(environ["ORQESTRA_REQUEST_ID"])
        if self._schedules is None:
            return self._response(
                start_response,
                "501 Not Implemented",
                {"error": "Schedules are not configured."},
                request_id_value,
                started,
            )
        try:
            if method == "GET" and path == "/api/schedules":
                limit = int(
                    parse_qs(str(environ.get("QUERY_STRING", "")))
                    .get("limit", ["20"])[0]
                )
                schedules = self._schedules.list(principal, limit=limit)
                return self._response(
                    start_response,
                    "200 OK",
                    {"schedules": [_schedule_json(item) for item in schedules]},
                    request_id_value,
                    started,
                )
            if method == "POST" and path == "/api/schedules":
                body = _read_json(
                    environ, max_body_bytes=self._max_body_bytes
                )
                schedule = self._schedules.create(
                    principal, _schedule_request(body)
                )
                return self._response(
                    start_response,
                    "201 Created",
                    {"schedule": _schedule_json(schedule)},
                    request_id_value,
                    started,
                )
            if (
                method == "POST"
                and path.startswith("/api/schedules/")
                and path.endswith(("/pause", "/resume"))
            ):
                action = path.rsplit("/", 1)[1]
                schedule_id = path.removeprefix("/api/schedules/").removesuffix(
                    f"/{action}"
                )
                body = _read_json(
                    environ, max_body_bytes=self._max_body_bytes
                )
                schedule = self._schedules.set_enabled(
                    principal,
                    schedule_id,
                    action == "resume",
                    expected_version=body["version"],  # type: ignore[arg-type]
                )
                return self._response(
                    start_response,
                    "200 OK",
                    {"schedule": _schedule_json(schedule)},
                    request_id_value,
                    started,
                )
            if method == "DELETE" and path.startswith("/api/schedules/"):
                schedule_id = path.removeprefix("/api/schedules/")
                self._schedules.delete(principal, schedule_id)
                return self._response(
                    start_response,
                    "200 OK",
                    {"status": "deleted"},
                    request_id_value,
                    started,
                )
        except ScheduleNotFound:
            return self._response(
                start_response,
                "404 Not Found",
                {"error": "Schedule not found."},
                request_id_value,
                started,
            )
        except PermissionError:
            return self._response(
                start_response,
                "403 Forbidden",
                {"error": "Request not authorized."},
                request_id_value,
                started,
            )
        except ScheduleConflict:
            return self._response(
                start_response,
                "409 Conflict",
                {"error": "Schedule changed; reload and retry."},
                request_id_value,
                started,
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return self._response(
                start_response,
                "400 Bad Request",
                {"error": "Invalid request."},
                request_id_value,
                started,
            )
        except RuntimeError:
            return self._response(
                start_response,
                "501 Not Implemented",
                {"error": "Schedules are not configured."},
                request_id_value,
                started,
            )
        return self._response(
            start_response,
            "404 Not Found",
            {"error": "Not found."},
            request_id_value,
            started,
        )

    def _submit(
        self,
        environ: dict[str, object],
        principal: Principal,
        start_response: Callable[[str, list[tuple[str, str]]], object],
        *,
        started: float,
    ) -> Iterable[bytes]:
        try:
            body = _read_json(environ, max_body_bytes=self._max_body_bytes)
            goal = body["goal"]
            if not isinstance(goal, str) or len(goal.strip()) > self._max_goal_chars:
                raise ValueError("goal exceeds the request limit")
            response = self._control.submit(principal, GoalRequest(goal))
        except PermissionError:
            _LOGGER.info(
                "request_rejected",
                extra={
                    "request_id": environ["ORQESTRA_REQUEST_ID"],
                    "reason": "authorization",
                },
            )
            return self._response(
                start_response,
                "403 Forbidden",
                {"error": "Request not authorized."},
                str(environ["ORQESTRA_REQUEST_ID"]),
                started,
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            _LOGGER.info(
                "request_rejected",
                extra={
                    "request_id": environ["ORQESTRA_REQUEST_ID"],
                    "reason": "invalid_payload",
                },
            )
            return self._response(
                start_response,
                "400 Bad Request",
                {"error": "Invalid request."},
                str(environ["ORQESTRA_REQUEST_ID"]),
                started,
            )
        except Exception:
            _LOGGER.exception(
                "request_failed",
                extra={"request_id": environ["ORQESTRA_REQUEST_ID"]},
            )
            return self._response(
                start_response,
                "500 Internal Server Error",
                {"error": "Request failed."},
                str(environ["ORQESTRA_REQUEST_ID"]),
                started,
            )
        return self._response(
            start_response,
            "200 OK",
            {"trace_id": response.trace_id, "report": _report_json(response.report)},
            str(environ["ORQESTRA_REQUEST_ID"]),
            started,
        )

    def _response(
        self,
        start_response: Callable[[str, list[tuple[str, str]]], object],
        status: str,
        payload: dict[str, object],
        current_request_id: str,
        started: float,
    ) -> Iterable[bytes]:
        body = json.dumps(payload, default=str, separators=(",", ":")).encode("utf-8")
        status_code = int(status.split(" ", 1)[0])
        route = "workflow" if "trace_id" in payload or "report" in payload else "request"
        self.metrics.record(route, status_code, monotonic() - started)
        start_response(
            status,
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("X-Request-ID", current_request_id),
            ],
        )
        return [body]


def _read_json(
    environ: dict[str, object], *, max_body_bytes: int = 16_384
) -> dict[str, object]:
    try:
        length = int(str(environ.get("CONTENT_LENGTH", "0")))
    except ValueError as exc:
        raise ValueError("Content-Length must be an integer.") from exc
    if length < 1 or length > max_body_bytes:
        raise ValueError("Request body exceeds the configured limit.")
    stream = environ.get("wsgi.input")
    if stream is None or not hasattr(stream, "read"):
        raise ValueError("Request body is missing.")
    raw = stream.read(length)
    if not isinstance(raw, bytes):
        raise ValueError("Request body is invalid.")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("Request body must be a JSON object.")
    return value


def _report_json(report: ReadWorkflowReport) -> dict[str, object]:
    return {
        "goal": report.goal,
        "state": report.state.value,
        "values": dict(report.values),
        "citations": list(report.citations),
        "query_hashes": list(report.query_hashes),
        "confidence": report.confidence,
        "trace_id": report.trace_id,
        "critique": (
            {
                "state": report.critique.state.value,
                "reason": report.critique.reason,
                "confidence": report.critique.confidence,
            }
            if report.critique is not None
            else None
        ),
    }


def _audit_json(event) -> dict[str, object]:
    return {
        "event_id": event.event_id,
        "org_id": event.org_id,
        "event_type": event.event_type,
        "actor_user_id": event.actor_user_id,
        "decision": event.decision,
        "reason": event.reason,
        "task_id": event.task_id,
        "approval_id": event.approval_id,
        "capability": event.capability,
        "payload": dict(event.payload),
        "occurred_at": event.occurred_at.isoformat(),
    }


def _memory_json(record) -> dict[str, object]:
    return {
        "memory_id": record.memory_id,
        "scope": record.scope.value,
        "classification": record.classification.value,
        "content": record.content,
        "provenance": {
            "source": record.provenance.source,
            "source_id": record.provenance.source_id,
            "recorded_by": record.provenance.recorded_by,
            "reason": record.provenance.reason,
        },
        "created_at": record.created_at.isoformat(),
    }


def _reports_json(reports: Iterable[ReadWorkflowReport]) -> list[dict[str, object]]:
    return [_report_json(report) for report in reports]


def _approval_json(approval: ApprovalRequest) -> dict[str, object]:
    return {
        "approval_id": approval.approval_id,
        "task_id": approval.task_id,
        "capability": approval.capability,
        "requester_id": approval.requester_id,
        "reason": approval.reason,
        "status": approval.status.value,
        "approver_id": approval.approver_id,
        "expires_at": approval.expires_at.isoformat(),
        "created_at": approval.created_at.isoformat(),
        "decided_at": (
            approval.decided_at.isoformat() if approval.decided_at else None
        ),
        "version": approval.version,
    }


def _schedule_request(body: dict[str, object]) -> ScheduleRequest:
    if set(body) - {"kind", "goal", "cron", "time_zone"}:
        raise ValueError("schedule request has unknown fields")
    kind_value = body.get("kind", ScheduleKind.GOVERNED_READ.value)
    if not isinstance(kind_value, str):
        raise ValueError("kind must be a string")
    cron = body.get("cron")
    goal = body.get("goal")
    time_zone = body.get("time_zone", "UTC")
    if (
        not isinstance(cron, str)
        or not isinstance(time_zone, str)
        or (goal is not None and not isinstance(goal, str))
    ):
        raise ValueError("schedule request fields are invalid")
    return ScheduleRequest(
        kind=ScheduleKind(kind_value),
        cron=cron,
        goal=goal,
        time_zone=time_zone,
    )


def _schedule_json(schedule: WorkflowSchedule) -> dict[str, object]:
    return {
        "schedule_id": schedule.schedule_id,
        "kind": schedule.kind.value,
        "goal": schedule.goal,
        "cron": schedule.cron,
        "time_zone": schedule.time_zone,
        "enabled": schedule.enabled,
        "version": schedule.version,
        "created_at": schedule.created_at.isoformat(),
        "updated_at": schedule.updated_at.isoformat(),
        "steps": [
            {"step_id": step.step_id, "capability": step.capability}
            for step in schedule.steps
        ],
    }
