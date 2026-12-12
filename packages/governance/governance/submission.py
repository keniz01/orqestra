"""Fail-closed external governance submission with pre-send redaction."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from execution_kernel import Principal

from .ledger import LedgerConflict
from .models import GovernanceEvent


class SubmissionError(RuntimeError):
    """Raised when an external governance submission cannot complete safely.

    Messages never echo submitted payloads, provider responses, or secrets.
    """


class TextRedactor(Protocol):
    """Redaction boundary applied to every free-text field before submission."""

    def redact(self, principal: Principal, *, org_id: str, text: str) -> str:
        ...


class GovernanceEventAppender(Protocol):
    """Immutable audit sink for governance integration events."""

    def append(self, event: GovernanceEvent) -> None:
        ...


class SubmissionTransport(Protocol):
    """Small injectable HTTP boundary for deterministic submission tests."""

    def send(
        self,
        endpoint: str,
        headers: Mapping[str, str],
        body: bytes,
        timeout: float,
        *,
        method: str = "POST",
    ) -> tuple[int, bytes]:
        ...


def _urlopen_transport(
    endpoint: str,
    headers: Mapping[str, str],
    body: bytes,
    timeout: float,
    *,
    method: str = "POST",
) -> tuple[int, bytes]:
    request = Request(endpoint, data=body, headers=dict(headers), method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except HTTPError as exc:
        return exc.code, exc.read()
    except (OSError, URLError, TimeoutError) as exc:
        raise SubmissionError("Governance endpoint is unreachable.") from exc


class _FunctionHttpTransport:
    """Adapt the default urlopen function to the transport protocol."""

    def send(
        self,
        endpoint: str,
        headers: Mapping[str, str],
        body: bytes,
        timeout: float,
        *,
        method: str = "POST",
    ) -> tuple[int, bytes]:
        return _urlopen_transport(endpoint, headers, body, timeout, method=method)



_OPENMETADATA_DATA_TYPES = {
    "UUID", "TEXT", "VARCHAR", "CHAR", "STRING", "INTEGER", "INT", "BIGINT",
    "SMALLINT", "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "BOOLEAN", "DATE",
    "TIME", "TIMESTAMP", "JSON", "BYTEINT", "BYTES",
}


def _openmetadata_data_type(data_type: object) -> str:
    candidate = str(data_type).strip().upper().split("(")[0].strip()
    return candidate if candidate in _OPENMETADATA_DATA_TYPES else "TEXT"


class OpenMetadataSubmissionClient:
    """Submit tenant-scoped metadata descriptions to the OpenMetadata API.

    Every description passes through the configured redaction boundary before
    any bytes leave the process. Redaction, transport, and response failures
    raise :class:`SubmissionError` or :class:`PermissionError` without echoing
    the payload. Successful submissions append an idempotent governance event;
    failed submissions append a best-effort failure event.
    """

    def __init__(
        self,
        endpoint: str,
        *,
        redactor: TextRedactor,
        audit_sink: GovernanceEventAppender | None = None,
        api_token: str | None = None,
        timeout_seconds: float = 5.0,
        max_description_chars: int = 12_000,
        transport: SubmissionTransport | None = None,
    ) -> None:
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("endpoint must use http or https without credentials, query, or fragment")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_description_chars < 1:
            raise ValueError("max_description_chars must be positive")
        if api_token is not None and not api_token.strip():
            raise ValueError("api_token must be non-empty when configured")
        self._endpoint = endpoint
        self._redactor = redactor
        self._audit_sink = audit_sink
        self._api_token = api_token.strip() if api_token else None
        self._timeout_seconds = timeout_seconds
        self._max_description_chars = max_description_chars
        self._transport = transport or _FunctionHttpTransport()

    def submit(
        self,
        principal: Principal,
        *,
        org_id: str,
        entity_type: str,
        entity_id: str,
        description: str,
    ) -> None:
        if not isinstance(org_id, str) or not org_id.strip():
            raise ValueError("org_id must be a non-empty string")
        if not isinstance(entity_type, str) or not entity_type.strip():
            raise ValueError("entity_type must be a non-empty string")
        if not isinstance(entity_id, str) or not entity_id.strip():
            raise ValueError("entity_id must be a non-empty string")
        if not isinstance(description, str) or not description.strip():
            raise ValueError("description must be a non-empty string")
        org_id = org_id.strip()
        entity_type = entity_type.strip()
        entity_id = entity_id.strip()
        if principal.org_id != org_id:
            raise PermissionError("Submission is not authorized for this tenant.")
        if len(description) > self._max_description_chars:
            raise ValueError("description exceeds the configured submission limit")

        redacted = self._redact(
            principal, org_id=org_id, entity_type=entity_type,
            entity_id=entity_id, description=description,
        )
        self._deliver(
            principal,
            org_id=org_id,
            entity_type=entity_type,
            entity_id=entity_id,
            payload={
                "orgId": org_id,
                "entityType": entity_type,
                "entityId": entity_id,
                "description": redacted,
            },
        )

    def submit_table(
        self,
        principal: Principal,
        *,
        org_id: str,
        database: str,
        schema: str,
        table: str,
        columns: list[tuple[str, str]],
        description: str,
        service: str | None = None,
    ) -> None:
        """Create/update one OpenMetadata table entity (PUT /api/v1/tables).

        The description is redacted before submission like every other
        free-text field; column names/types are schema metadata supplied by
        the server-owned catalog, never by the submitting user.
        """
        for value, name in ((org_id, "org_id"), (database, "database"),
                            (schema, "schema"), (table, "table")):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        org_id = org_id.strip()
        if principal.org_id != org_id:
            raise PermissionError("Submission is not authorized for this tenant.")
        if not isinstance(description, str) or not description.strip():
            raise ValueError("description must be a non-empty string")
        if len(description) > self._max_description_chars:
            raise ValueError("description exceeds the configured submission limit")
        entity_id = f"{database.strip()}.{schema.strip()}.{table.strip()}"
        redacted = self._redact(
            principal, org_id=org_id, entity_type="table",
            entity_id=entity_id, description=description,
        )
        self._deliver(
            principal,
            org_id=org_id,
            entity_type="table",
            entity_id=entity_id,
            payload={
                "name": table.strip(),
                "displayName": table.strip(),
                "description": redacted,
                # CreateTable.databaseSchema is the parent schema FQN string:
                # "<service>.<database>.<schema>" (service optional for
                # deployments addressing schemas by database-relative FQN).
                "databaseSchema": (
                    f"{service.strip()}.{database.strip()}.{schema.strip()}"
                    if service and service.strip()
                    else f"{database.strip()}.{schema.strip()}"
                ),
                "columns": [
                    {"name": name.strip(), "dataType": _openmetadata_data_type(dtype)}
                    for name, dtype in columns
                    if isinstance(name, str) and name.strip()
                ],
            },
            path="/api/v1/tables",
            method="PUT",
        )

    def _headers(self) -> dict[str, str]:
        headers = {"content-type": "application/json"}
        if self._api_token:
            headers["Authorization"] = f"Bearer {self._api_token}"
        return headers

    def _redact(
        self, principal: Principal, *, org_id: str, entity_type: str,
        entity_id: str, description: str,
    ) -> str:
        try:
            redacted = self._redactor.redact(principal, org_id=org_id, text=description)
        except PermissionError:
            raise
        except Exception as exc:
            self._record_failure(
                principal, org_id=org_id, entity_type=entity_type,
                entity_id=entity_id, category="redaction",
            )
            raise SubmissionError(
                "Redaction is unavailable; submission aborted."
            ) from exc
        if not isinstance(redacted, str) or not redacted.strip():
            self._record_failure(
                principal, org_id=org_id, entity_type=entity_type,
                entity_id=entity_id, category="redaction",
            )
            raise SubmissionError(
                "Redaction returned no usable result; submission aborted."
            )
        return redacted

    def _deliver(
        self, principal: Principal, *, org_id: str, entity_type: str,
        entity_id: str, payload: Mapping[str, object],
        path: str | None = None, method: str = "POST",
    ) -> None:
        endpoint = self._endpoint if path is None else self._endpoint.rstrip("/") + path
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        try:
            status, raw = self._transport.send(
                endpoint, self._headers(), body, self._timeout_seconds,
                method=method,
            )
        except SubmissionError:
            self._record_failure(
                principal, org_id=org_id, entity_type=entity_type,
                entity_id=entity_id, category="transport",
            )
            raise
        except Exception as exc:
            self._record_failure(
                principal, org_id=org_id, entity_type=entity_type,
                entity_id=entity_id, category="transport",
            )
            raise SubmissionError(
                "Governance endpoint is unreachable."
            ) from exc
        if not 200 <= status < 300:
            self._record_failure(
                principal, org_id=org_id, entity_type=entity_type,
                entity_id=entity_id, category="response",
            )
            raise SubmissionError(
                f"Governance endpoint rejected the submission with HTTP {status}."
            )
        try:
            response = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._record_failure(
                principal, org_id=org_id, entity_type=entity_type,
                entity_id=entity_id, category="response",
            )
            raise SubmissionError("Governance endpoint returned a malformed response.") from exc
        if not isinstance(response, Mapping):
            self._record_failure(
                principal, org_id=org_id, entity_type=entity_type,
                entity_id=entity_id, category="response",
            )
            raise SubmissionError("Governance endpoint returned a malformed response.")
        self._record_success(principal, org_id=org_id, entity_type=entity_type, entity_id=entity_id)

    def _record_success(
        self, principal: Principal, *, org_id: str, entity_type: str, entity_id: str,
    ) -> None:
        if self._audit_sink is not None:
            try:
                self._audit_sink.append(
                    GovernanceEvent(
                        event_id=(
                            f"governance.submitted:{org_id}:"
                            f"{entity_type}:{entity_id}:{principal.user_id}"
                        ),
                        org_id=org_id,
                        event_type="governance.submitted",
                        actor_user_id=principal.user_id,
                        decision="allow",
                        reason="External governance metadata submitted after redaction.",
                        capability="governance.submit",
                        payload={
                            "entity_type": entity_type,
                            "entity_id": entity_id,
                        },
                    )
                )
            except LedgerConflict:
                pass
            except Exception as exc:
                raise SubmissionError(
                    "Submission succeeded but the audit event could not be recorded."
                ) from exc

    def _record_failure(
        self,
        principal: Principal,
        *,
        org_id: str,
        entity_type: str,
        entity_id: str,
        category: str,
    ) -> None:
        if self._audit_sink is None:
            return
        try:
            self._audit_sink.append(
                GovernanceEvent(
                    event_id=(
                        f"governance.submission_failed:{org_id}:"
                        f"{entity_type}:{entity_id}:{principal.user_id}:{category}"
                    ),
                    org_id=org_id,
                    event_type="governance.submission_failed",
                    actor_user_id=principal.user_id,
                    decision="deny",
                    reason="External governance submission failed closed.",
                    capability="governance.submit",
                    payload={
                        "entity_type": entity_type,
                        "entity_id": entity_id,
                        "category": category,
                    },
                )
            )
        except Exception:
            pass
