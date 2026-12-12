from __future__ import annotations

import json

import pytest
from execution_kernel import Principal
from governance import (
    LedgerConflict,
    OpenMetadataSubmissionClient,
    SubmissionError,
)

ENDPOINT = "https://metadata.example.test/api/v1/governance"

# Explicit test fixture (Wave 3-C): recording governance-event sink for
# submission-logic tests. Ledger authority itself is covered by live
# PostgreSQL tests in test_ledger.py.
class _FakeLedger:
    def __init__(self) -> None:
        self._events: list = []

    def append(self, event) -> None:
        existing = next((e for e in self._events if e.event_id == event.event_id), None)
        if existing is not None:
            if existing != event:
                raise LedgerConflict("Event ID is already bound to different data.")
            return
        self._events.append(event)

    def events_for(self, principal, *, task_id=None):
        return tuple(
            e for e in self._events
            if e.org_id == principal.org_id and (task_id is None or e.task_id == task_id)
        )




def principal(org_id: str = "org-1") -> Principal:
    return Principal(user_id="user-1", org_id=org_id)


class RecordingRedactor:
    def __init__(self, result: str = "[REDACTED]", error: Exception | None = None):
        self.result = result
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def redact(self, principal: Principal, *, org_id: str, text: str) -> str:
        self.calls.append((org_id, text))
        if self.error is not None:
            raise self.error
        return self.result


class RecordingTransport:
    def __init__(
        self,
        status: int = 200,
        response: bytes | None = None,
        error: Exception | None = None,
    ):
        self.status = status
        self.response = (
            response if response is not None else b'{"id": "submitted-1"}'
        )
        self.error = error
        self.calls: list[tuple[str, dict, bytes, float]] = []
        self.methods: list[str] = []

    def send(self, endpoint, headers, body, timeout, *, method="POST"):
        self.calls.append((endpoint, dict(headers), body, timeout))
        self.methods.append(method)
        if self.error is not None:
            raise self.error
        return self.status, self.response


def submit(
    client: OpenMetadataSubmissionClient,
    *,
    org_id: str = "org-1",
    description: str = "contact ada@example.com",
    who: Principal | None = None,
) -> None:
    client.submit(
        who or principal(org_id),
        org_id=org_id,
        entity_type="table",
        entity_id="warehouse.orders",
        description=description,
    )


def test_submission_redacts_before_send_and_records_idempotent_event():
    redactor = RecordingRedactor(result="contact [REDACTED]")
    transport = RecordingTransport()
    ledger = _FakeLedger()
    client = OpenMetadataSubmissionClient(
        ENDPOINT, redactor=redactor, audit_sink=ledger, transport=transport
    )

    submit(client)
    submit(client)

    assert redactor.calls == [
        ("org-1", "contact ada@example.com"),
        ("org-1", "contact ada@example.com"),
    ]
    assert len(transport.calls) == 2
    endpoint, headers, body, timeout = transport.calls[0]
    assert endpoint == ENDPOINT
    assert headers["content-type"] == "application/json"
    assert timeout == 5.0
    sent = json.loads(body)
    assert sent["description"] == "contact [REDACTED]"
    assert sent["orgId"] == "org-1"
    assert "ada@example.com" not in body.decode("utf-8")

    events = ledger.events_for(principal())
    assert [event.event_type for event in events] == ["governance.submitted"]
    assert events[0].event_id == (
        "governance.submitted:org-1:table:warehouse.orders:user-1"
    )
    assert events[0].payload == {
        "entity_type": "table",
        "entity_id": "warehouse.orders",
    }


def test_submission_rejects_cross_tenant_principal_before_any_io():
    redactor = RecordingRedactor()
    transport = RecordingTransport()
    ledger = _FakeLedger()
    client = OpenMetadataSubmissionClient(
        ENDPOINT, redactor=redactor, audit_sink=ledger
    )

    with pytest.raises(PermissionError):
        submit(client, org_id="org-2", who=principal("org-1"))

    assert redactor.calls == []
    assert transport.calls == []
    assert ledger.events_for(principal("org-2")) == ()


def test_submission_fails_closed_when_redaction_is_unavailable():
    redactor = RecordingRedactor(error=RuntimeError("provider exploded"))
    transport = RecordingTransport()
    ledger = _FakeLedger()
    client = OpenMetadataSubmissionClient(
        ENDPOINT, redactor=redactor, audit_sink=ledger
    )

    with pytest.raises(SubmissionError, match="Redaction is unavailable"):
        submit(client)

    assert transport.calls == []
    failure = ledger.events_for(principal())[0]
    assert failure.event_type == "governance.submission_failed"
    assert failure.decision == "deny"
    assert failure.payload["category"] == "redaction"


def test_submission_propagates_tenant_denial_from_redactor():
    redactor = RecordingRedactor(error=PermissionError("tenant boundary"))
    transport = RecordingTransport()
    client = OpenMetadataSubmissionClient(ENDPOINT, redactor=redactor)

    with pytest.raises(PermissionError):
        submit(client)

    assert transport.calls == []


def test_submission_rejects_empty_redaction_result():
    redactor = RecordingRedactor(result="   ")
    transport = RecordingTransport()
    ledger = _FakeLedger()
    client = OpenMetadataSubmissionClient(
        ENDPOINT, redactor=redactor, audit_sink=ledger
    )

    with pytest.raises(SubmissionError, match="no usable result"):
        submit(client)

    assert transport.calls == []
    assert ledger.events_for(principal())[0].payload["category"] == "redaction"


def test_submission_transport_failure_is_sanitized_and_audited():
    redactor = RecordingRedactor()
    transport = RecordingTransport(error=OSError("connection refused"))
    ledger = _FakeLedger()
    client = OpenMetadataSubmissionClient(
        ENDPOINT, redactor=redactor, audit_sink=ledger, transport=transport
    )

    with pytest.raises(SubmissionError, match="unreachable") as raised:
        submit(client, description="password is hunter2")

    assert "hunter2" not in str(raised.value)
    failure = ledger.events_for(principal())[0]
    assert failure.event_type == "governance.submission_failed"
    assert failure.payload["category"] == "transport"


def test_submission_rejects_non_success_status_without_echoing_payload():
    redactor = RecordingRedactor()
    transport = RecordingTransport(status=403, response=b"forbidden detail")
    ledger = _FakeLedger()
    client = OpenMetadataSubmissionClient(
        ENDPOINT, redactor=redactor, audit_sink=ledger, transport=transport
    )

    with pytest.raises(SubmissionError, match="HTTP 403") as raised:
        submit(client, description="secret-value")

    assert "secret-value" not in str(raised.value)
    assert "forbidden detail" not in str(raised.value)
    failure = ledger.events_for(principal())[0]
    assert failure.payload["category"] == "response"


@pytest.mark.parametrize(
    "response",
    [b"not-json", b'"just a string"', b"[1, 2]"],
)
def test_submission_rejects_malformed_responses(response: bytes):
    redactor = RecordingRedactor()
    transport = RecordingTransport(response=response)
    client = OpenMetadataSubmissionClient(
        ENDPOINT, redactor=redactor, transport=transport
    )

    with pytest.raises(SubmissionError, match="malformed"):
        submit(client)


def test_submission_requires_auditable_success_when_sink_fails():
    class BrokenLedger:
        def append(self, event):
            raise RuntimeError("ledger offline")

    client = OpenMetadataSubmissionClient(
        ENDPOINT,
        redactor=RecordingRedactor(),
        audit_sink=BrokenLedger(),
        transport=RecordingTransport(),
    )

    with pytest.raises(SubmissionError, match="audit event"):
        submit(client)


def test_submission_rejects_invalid_endpoints_and_limits():
    with pytest.raises(ValueError, match="endpoint"):
        OpenMetadataSubmissionClient(
            "ftp://metadata.example.test/upload",
            redactor=RecordingRedactor(),
        )
    with pytest.raises(ValueError, match="endpoint"):
        OpenMetadataSubmissionClient(
            "https://user:pass@metadata.example.test/api",
            redactor=RecordingRedactor(),
        )
    with pytest.raises(ValueError, match="endpoint"):
        OpenMetadataSubmissionClient(
            f"{ENDPOINT}?token=abc",
            redactor=RecordingRedactor(),
        )

    client = OpenMetadataSubmissionClient(
        ENDPOINT,
        redactor=RecordingRedactor(),
        max_description_chars=5,
    )
    with pytest.raises(ValueError, match="limit"):
        submit(client, description="too long for the limit")


def test_submission_sends_bearer_token_when_configured():
    transport = RecordingTransport()
    client = OpenMetadataSubmissionClient(
        ENDPOINT,
        redactor=RecordingRedactor(),
        api_token="test-token",
        transport=transport,
    )
    submit(client)
    assert transport.calls[0][1]["Authorization"] == "Bearer test-token"


def test_submit_table_puts_redacted_openmetadata_table_entity():
    transport = RecordingTransport()
    ledger = _FakeLedger()
    client = OpenMetadataSubmissionClient(
        ENDPOINT,
        redactor=RecordingRedactor(result="[REDACTED]"),
        audit_sink=ledger,
        api_token="test-token",
        transport=transport,
    )

    client.submit_table(
        principal(),
        org_id="org-1",
        database="orqestra",
        schema="warehouse",
        table="orders",
        columns=[("id", "uuid"), ("total", "numeric(10,2)"), ("misc", "weirdtype")],
        description="Orders table contact ada@example.com",
    )

    endpoint, headers, body, _timeout = transport.calls[0]
    assert endpoint == ENDPOINT.rstrip("/") + "/api/v1/tables"
    assert transport.methods == ["PUT"]
    assert headers["Authorization"] == "Bearer test-token"
    sent = json.loads(body)
    assert sent["name"] == "orders"
    assert sent["description"] == "[REDACTED]"
    assert sent["databaseSchema"] == {
        "name": "warehouse",
        "database": {"name": "orqestra"},
    }
    assert sent["columns"] == [
        {"name": "id", "dataType": "UUID"},
        {"name": "total", "dataType": "NUMERIC"},
        {"name": "misc", "dataType": "TEXT"},
    ]
    assert "ada@example.com" not in body.decode("utf-8")
    events = ledger.events_for(principal())
    assert [e.event_type for e in events] == ["governance.submitted"]
    assert events[0].payload["entity_id"] == "orqestra.warehouse.orders"
