"""Small WSGI adapter for the transport-neutral governed read boundary."""

from __future__ import annotations

import csv
import io
import json
import logging
from time import monotonic
from collections.abc import Callable, Iterable, Mapping
from typing import Protocol
from urllib.parse import parse_qs

from execution_kernel import Principal

from .approvals import ApprovalInboxControl
from .expert_sql import ExpertQueryControl, ExpertQueryRequest
from .service import (
    GovernedReadControl,
    GoalRequest,
    TenantExecutionQuotaExceeded,
)
from approval_plane import (
    ApprovalConflict,
    ApprovalNotFound,
    ApprovalRequest,
    ApprovalScopeError,
)
from read_workflows import ReadWorkflowReport
from read_workflows.serialization import (
    serialize_evidence,
    serialize_plan_provenance,
)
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
        expert_query: ExpertQueryControl | None = None,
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
        self._expert_query = expert_query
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
            except TenantExecutionQuotaExceeded:
                return self._response(
                    start_response,
                    "429 Too Many Requests",
                    {"error": "Tenant execution quota exceeded."},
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
        if (
            method == "GET"
            and path.startswith("/api/workflows/")
            and path.endswith("/export")
        ):
            trace_id = path[len("/api/workflows/") : -len("/export")].rstrip("/")
            export_format = (
                parse_qs(str(environ.get("QUERY_STRING", "")))
                .get("format", ["json"])[0]
                .strip()
                .lower()
            )
            try:
                report = self._control.report_for(principal, trace_id)
            except (PermissionError, ValueError) as exc:
                _LOGGER.info("Export request rejected: %s", exc)
                report = None
            if report is None:
                return self._response(
                    start_response,
                    "404 Not Found",
                    {"error": "Report not found."},
                    current_request_id,
                    started,
                )
            try:
                content_type, filename, export_body = _report_export(
                    report, export_format
                )
            except ValueError:
                return self._response(
                    start_response,
                    "400 Bad Request",
                    {"error": "Unsupported export format."},
                    current_request_id,
                    started,
                )
            return self._raw_response(
                start_response,
                "200 OK",
                export_body,
                content_type,
                current_request_id,
                started,
                headers=(("Content-Disposition", f'attachment; filename="{filename}"'),),
            )
        if (
            method == "GET"
            and path.startswith("/api/workflows/")
            and path.endswith("/timeline")
        ):
            trace_id = path[len("/api/workflows/") : -len("/timeline")].rstrip("/")
            try:
                timeline = self._control.timeline_for(principal, trace_id)
            except (PermissionError, ValueError) as exc:
                _LOGGER.info("Timeline request rejected: %s", exc)
                timeline = None
            if timeline is None:
                return self._response(
                    start_response,
                    "404 Not Found",
                    {"error": "Workflow not found."},
                    current_request_id,
                    started,
                )
            return self._response(
                start_response,
                "200 OK",
                {"timeline": _timeline_json(timeline)},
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
        if method == "POST" and path == "/api/query":
            if self._expert_query is None:
                return self._response(
                    start_response,
                    "501 Not Implemented",
                    {"error": "Expert SQL mode is not configured."},
                    current_request_id,
                    started,
                )
            try:
                body = _read_json(environ, max_body_bytes=self._max_body_bytes)
                if set(body) - {"database_id", "sql", "params"}:
                    raise ValueError("query request has unknown fields")
                database_id = body.get("database_id")
                sql = body.get("sql")
                params = body.get("params", {})
                if not isinstance(database_id, str) or not isinstance(sql, str):
                    raise ValueError("database_id and sql must be strings")
                if not isinstance(params, Mapping):
                    raise ValueError("params must be an object")
                request = ExpertQueryRequest(
                    database_id=database_id,
                    sql=sql,
                    params=params,
                )
                result = self._expert_query.execute(principal, request)
            except PermissionError as exc:
                _LOGGER.info("Expert query denied: %s", exc)
                return self._response(
                    start_response,
                    "403 Forbidden",
                    {"error": "Query was not authorized."},
                    current_request_id,
                    started,
                )
            except ValueError as exc:
                _LOGGER.info("Expert query rejected: %s", exc)
                return self._response(
                    start_response,
                    "400 Bad Request",
                    {"error": "Invalid query request."},
                    current_request_id,
                    started,
                )
            return self._response(
                start_response,
                "200 OK",
                {"result": _expert_result_json(result)},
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
        except TenantExecutionQuotaExceeded:
            return self._response(
                start_response,
                "429 Too Many Requests",
                {"error": "Tenant execution quota exceeded."},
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

    def _raw_response(
        self,
        start_response: Callable[[str, list[tuple[str, str]]], object],
        status: str,
        body: bytes,
        content_type: str,
        current_request_id: str,
        started: float,
        *,
        headers: Iterable[tuple[str, str]] = (),
    ) -> Iterable[bytes]:
        status_code = int(status.split(" ", 1)[0])
        self.metrics.record("workflow", status_code, monotonic() - started)
        start_response(
            status,
            [
                ("Content-Type", content_type),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("X-Request-ID", current_request_id),
                *headers,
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
        "evidence": [serialize_evidence(item) for item in report.evidence],
        "plan_provenance": (
            serialize_plan_provenance(report.plan_provenance)
            if report.plan_provenance is not None
            else None
        ),
    }


def _expert_result_json(result) -> dict[str, object]:
    return {
        "database_id": result.database_id,
        "query_hash": result.query_hash,
        "rows": [dict(row) for row in result.rows],
        "truncated": result.truncated,
        "result_bytes": result.result_bytes,
    }


def _timeline_json(timeline) -> dict[str, object]:
    return {
        "trace_id": timeline.trace_id,
        "task_status": timeline.task_status,
        "version": timeline.version,
        "report_state": timeline.report_state,
        "updated_at": timeline.updated_at,
        "steps": [
            {
                "step_id": step.step_id,
                "capability": step.capability,
                "status": step.status,
                "observed_at": step.observed_at,
            }
            for step in timeline.steps
        ],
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


def _report_export(
    report: ReadWorkflowReport, format_name: str
) -> tuple[str, str, bytes]:
    stem = _safe_filename(report.trace_id)
    if format_name == "csv":
        return (
            "text/csv; charset=utf-8",
            f"{stem}.csv",
            _report_csv(report).encode("utf-8"),
        )
    if format_name in {"md", "markdown"}:
        return (
            "text/markdown; charset=utf-8",
            f"{stem}.md",
            _report_markdown(report).encode("utf-8"),
        )
    if format_name == "json":
        return (
            "application/json",
            f"{stem}.json",
            json.dumps(_report_json(report), default=str, indent=2).encode("utf-8"),
        )
    raise ValueError("unsupported export format")


def _safe_filename(trace_id: str) -> str:
    cleaned = "".join(
        character if character.isalnum() or character in "-_." else "_"
        for character in trace_id
    )
    return cleaned.strip("._") or "report"


def _csv_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, default=str, sort_keys=True)
    else:
        text = str(value)
    if text.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


def _report_csv(report: ReadWorkflowReport) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["section", "key", "value"])
    writer.writerow(["report", "goal", _csv_cell(report.goal)])
    writer.writerow(["report", "state", _csv_cell(report.state.value)])
    writer.writerow(["report", "confidence", _csv_cell(report.confidence)])
    writer.writerow(["report", "trace_id", _csv_cell(report.trace_id)])
    if report.critique is not None:
        writer.writerow(["critique", "state", _csv_cell(report.critique.state.value)])
        writer.writerow(["critique", "reason", _csv_cell(report.critique.reason)])
        writer.writerow(
            ["critique", "confidence", _csv_cell(report.critique.confidence)]
        )
    for key, value in report.values.items():
        writer.writerow(["value", _csv_cell(key), _csv_cell(value)])
    for reference in report.citations:
        writer.writerow(["citation", "", _csv_cell(reference)])
    for query_hash in report.query_hashes:
        writer.writerow(["query_hash", "", _csv_cell(query_hash)])
    for item in report.evidence:
        writer.writerow(["evidence", "source", _csv_cell(item.source)])
        writer.writerow(["evidence", "reference", _csv_cell(item.reference)])
        writer.writerow(["evidence", "capability", _csv_cell(item.capability)])
        writer.writerow(
            ["evidence", "observed_at", _csv_cell(item.observed_at.isoformat())]
        )
        writer.writerow(["evidence", "query_hash", _csv_cell(item.query_hash)])
        writer.writerow(["evidence", "metadata", _csv_cell(dict(item.metadata))])
    if report.plan_provenance is not None:
        writer.writerow(
            ["plan", "provider", _csv_cell(report.plan_provenance.provider)]
        )
        writer.writerow(["plan", "model", _csv_cell(report.plan_provenance.model)])
        writer.writerow(
            [
                "plan",
                "prompt_version",
                _csv_cell(report.plan_provenance.prompt_version),
            ]
        )
        for reference in report.plan_provenance.context_references:
            writer.writerow(["plan", "context_reference", _csv_cell(reference)])
    return buffer.getvalue()


def _report_markdown(report: ReadWorkflowReport) -> str:
    lines = [
        "# Governed read report",
        "",
        f"- Goal: {report.goal}",
        f"- State: {report.state.value}",
        f"- Confidence: {report.confidence if report.confidence is not None else 'n/a'}",
        f"- Trace: {report.trace_id}",
        "",
        "## Values",
        "",
        "```json",
        json.dumps(dict(report.values), default=str, indent=2, sort_keys=True),
        "```",
        "",
        "## Evidence",
        "",
    ]
    if report.evidence:
        lines.extend(
            [
                "| Source | Reference | Capability | Observed | Query hash |",
                "|---|---|---|---|---|",
            ]
        )
        for item in report.evidence:
            lines.append(
                "| "
                + " | ".join(
                    _md_cell(value)
                    for value in (
                        item.source,
                        item.reference,
                        item.capability,
                        item.observed_at.isoformat(),
                        item.query_hash,
                    )
                )
                + " |"
            )
    else:
        lines.append("No evidence records.")
    lines.extend(["", "## Citations", ""])
    if report.citations:
        lines.extend(f"- {reference}" for reference in report.citations)
    else:
        lines.append("- none")
    lines.extend(["", "## Query hashes", ""])
    if report.query_hashes:
        lines.extend(f"- `{query_hash}`" for query_hash in report.query_hashes)
    else:
        lines.append("- none")
    lines.extend(["", "## Plan provenance", ""])
    if report.plan_provenance is not None:
        lines.extend(
            [
                f"- Provider: {report.plan_provenance.provider}",
                f"- Model: {report.plan_provenance.model}",
                f"- Prompt version: {report.plan_provenance.prompt_version}",
            ]
        )
        lines.extend(
            f"- Context: {reference}"
            for reference in report.plan_provenance.context_references
        )
    else:
        lines.append("Not recorded.")
    lines.extend(["", "## Critique", ""])
    if report.critique is not None:
        lines.extend(
            [
                f"- State: {report.critique.state.value}",
                f"- Reason: {report.critique.reason}",
            ]
        )
    else:
        lines.append("No critique.")
    lines.append("")
    return "\n".join(lines)


def _md_cell(value: object) -> str:
    if value is None:
        return ""
    return str(value).replace("|", "\\|").replace("\n", " ")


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
