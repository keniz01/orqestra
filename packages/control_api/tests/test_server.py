import json
from datetime import datetime, timezone

import pytest

from control_api.audit import (
    GovernanceAuditSink,
    ImmutableAuditDeliveryError,
    ObservedAuditSink,
    S3ObjectLockAuditSink,
    persist_kernel_audit,
)
from execution_kernel import AuditEvent
from governance import GovernanceEvent


class _RecordingStore:
    def __init__(self) -> None:
        self.events = []

    def append(self, event) -> None:
        self.events.append(event)


class _RecordingObjectStore:
    def __init__(self) -> None:
        self.calls = []

    def put_object(self, **kwargs) -> None:
        self.calls.append(kwargs)


class _FailingImmutableSink:
    def append(self, event) -> None:
        raise ImmutableAuditDeliveryError("external sink unavailable")


def test_s3_object_lock_sink_writes_compliance_retained_evidence():
    client = _RecordingObjectStore()
    sink = S3ObjectLockAuditSink(
        client,
        "audit-bucket",
        prefix="evidence",
        retention_days=7,
    )
    event = GovernanceEvent(
        org_id="org-1",
        event_type="policy.denied",
        actor_user_id="user-1",
        decision="deny",
        reason="Policy denied.",
        payload={"policy_version": "v1"},
        occurred_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )

    sink.append(event)

    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["Bucket"] == "audit-bucket"
    assert call["Key"].startswith("evidence/org-1/2026/01/02/")
    assert call["IfNoneMatch"] == "*"
    assert call["ObjectLockMode"] == "COMPLIANCE"
    assert call["Metadata"]["evidence-sha256"]
    evidence = json.loads(call["Body"])
    assert evidence["event_id"] == event.event_id
    assert evidence["evidence_sha256"] == call["Metadata"]["evidence-sha256"]


def test_governance_audit_sink_propagates_immutable_delivery_failure():
    store = _RecordingStore()
    sink = GovernanceAuditSink(store, _FailingImmutableSink())
    event = GovernanceEvent(
        org_id="org-1",
        event_type="policy.denied",
        actor_user_id="user-1",
        decision="deny",
        reason="Policy denied.",
    )

    with pytest.raises(ImmutableAuditDeliveryError):
        sink.append(event)

    assert store.events == [event]


def test_kernel_audit_is_persisted_as_tenant_scoped_governance_event():
    store = _RecordingStore()
    occurred_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
    event = AuditEvent(
        event_type="capability_decision",
        user_id="user-1",
        org_id="org-1",
        capability="data.execute_read_query",
        database_id="analytics",
        decision="deny",
        reason="Policy denied.",
        query_hash="query-hash",
        task_id="task-1",
        agent_id="agent-1",
        occurred_at=occurred_at,
        payload={"policy_version": "v1"},
    )

    persist_kernel_audit(store, event)

    assert len(store.events) == 1
    persisted = store.events[0]
    assert persisted.org_id == "org-1"
    assert persisted.actor_user_id == "user-1"
    assert persisted.event_type == "kernel.capability_decision"
    assert persisted.decision == "deny"
    assert persisted.task_id == "task-1"
    assert persisted.capability == "data.execute_read_query"
    assert persisted.payload == {
        "policy_version": "v1",
        "database_id": "analytics",
        "query_hash": "query-hash",
        "agent_id": "agent-1",
        "occurred_at": occurred_at.isoformat(),
    }


def test_production_audit_sink_requires_and_wires_worm_configuration(
    monkeypatch,
):
    client = object()
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", "production")
    monkeypatch.setenv("ORQESTRA_AUDIT_WORM_BUCKET", "audit-bucket")
    monkeypatch.setenv("ORQESTRA_AUDIT_WORM_PREFIX", "evidence")
    monkeypatch.setenv("ORQESTRA_AUDIT_WORM_REGION", "eu-west-1")
    monkeypatch.setenv("ORQESTRA_AUDIT_WORM_RETENTION_DAYS", "365")
    monkeypatch.setattr(
        "boto3.client",
        lambda service, *, endpoint_url, region_name: (
            client
            if (
                service == "s3"
                and endpoint_url is None
                and region_name == "eu-west-1"
            )
            else None
        ),
    )

    sink = S3ObjectLockAuditSink.from_environment(
        bucket="audit-bucket",
        prefix="evidence",
        region_name="eu-west-1",
        retention_days=365,
    )

    assert isinstance(sink, S3ObjectLockAuditSink)
    assert sink.client is client
    assert sink.bucket == "audit-bucket"
    assert sink.prefix == "evidence"
    assert sink.retention_days == 365


def test_production_audit_sink_fails_without_worm_bucket():
    with pytest.raises(ValueError, match="Audit WORM bucket must not be empty"):
        S3ObjectLockAuditSink.from_environment(bucket="")


def test_observed_audit_sink_counts_failures_and_keeps_failing_closed():
    failures: list[None] = []

    class _Sink:
        def __init__(self) -> None:
            self.events = []

        def append(self, event) -> None:
            if getattr(event, "org_id", None) == "org-fail":
                raise ImmutableAuditDeliveryError("external sink unavailable")
            self.events.append(event)

    sink = _Sink()
    observed = ObservedAuditSink(sink, on_failure=lambda: failures.append(None))
    good = GovernanceEvent(
        org_id="org-1",
        event_type="test",
        actor_user_id="user-1",
        decision="allow",
        reason="test",
    )
    bad = GovernanceEvent(
        org_id="org-fail",
        event_type="test",
        actor_user_id="user-1",
        decision="allow",
        reason="test",
    )

    observed.append(good)
    with pytest.raises(ImmutableAuditDeliveryError):
        observed.append(bad)

    assert sink.events == [good]
    assert failures == [None]


def test_credential_rotation_event_is_redacted_and_tenant_scoped():
    from control_api.audit import record_credential_rotation
    from execution_kernel import Principal

    class _Store:
        def __init__(self):
            self.events = []

        def append(self, event):
            self.events.append(event)

    store = _Store()
    rotated_at = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
    event = record_credential_rotation(
        store,
        Principal(user_id="ops-1", org_id="org-1"),
        credential_reference="connectors/org-1/default",
        rotated_at=rotated_at,
    )

    assert event.event_type == "credential.rotated"
    assert event.org_id == "org-1"
    assert event.actor_user_id == "ops-1"
    assert store.events == [event]
    assert event.payload == {
        "credential_reference": "connectors/org-1/default",
        "rotated_at": "2026-12-21T12:00:00+00:00",
    }
    with pytest.raises(ValueError, match="bounded"):
        record_credential_rotation(
            store,
            Principal(user_id="ops-1", org_id="org-1"),
            credential_reference="bad\nreference",
        )
