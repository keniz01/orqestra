"""Durable adapters for execution-kernel audit events."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from execution_kernel import AuditEvent, Principal
from governance import GovernanceEvent


class GovernanceEventAppender(Protocol):
    """Durable sink for tenant-scoped governance events."""

    def append(self, event: GovernanceEvent) -> None:
        ...


class ImmutableAuditSink(Protocol):
    """External append-only evidence boundary for high-value audit events."""

    def append(self, event: GovernanceEvent) -> None:
        ...


class ImmutableAuditDeliveryError(RuntimeError):
    """Raised when immutable external audit delivery cannot be confirmed."""


@dataclass(frozen=True, slots=True)
class S3ObjectLockAuditSink:
    """Write audit evidence to an S3 bucket configured with Object Lock."""

    client: Any
    bucket: str
    prefix: str = "orqestra-audit"
    retention_days: int = 2555

    @classmethod
    def from_environment(
        cls,
        *,
        bucket: str,
        prefix: str = "orqestra-audit",
        endpoint_url: str | None = None,
        region_name: str = "us-east-1",
        retention_days: int = 2555,
    ) -> "S3ObjectLockAuditSink":
        if not bucket.strip():
            raise ValueError("Audit WORM bucket must not be empty.")
        if not prefix.strip() or prefix.startswith("/"):
            raise ValueError("Audit WORM prefix must be relative and non-empty.")
        if retention_days < 1:
            raise ValueError("Audit WORM retention must be at least one day.")
        import boto3

        return cls(
            boto3.client(
                "s3",
                endpoint_url=endpoint_url or None,
                region_name=region_name,
            ),
            bucket,
            prefix.rstrip("/"),
            retention_days,
        )

    def append(self, event: GovernanceEvent) -> None:
        payload = immutable_audit_payload(event)
        body = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
        evidence_hash = hashlib.sha256(body).hexdigest()
        payload["evidence_sha256"] = evidence_hash
        body = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
        key = (
            f"{self.prefix}/{event.org_id}/"
            f"{event.occurred_at.astimezone(timezone.utc):%Y/%m/%d}/"
            f"{event.event_id}.json"
        )
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self.client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=body,
                ContentType="application/json",
                IfNoneMatch="*",
                Metadata={"evidence-sha256": evidence_hash},
                ObjectLockMode="COMPLIANCE",
                ObjectLockRetainUntilDate=(
                    datetime.now(timezone.utc) + timedelta(days=self.retention_days)
                ),
            )
        except (BotoCoreError, ClientError) as exc:
            _raise_immutable_delivery_error(self.client, self.bucket, key, evidence_hash, exc)


class ObservedAuditSink:
    """Count immutable audit delivery failures without swallowing them."""

    def __init__(
        self, sink: ImmutableAuditSink, *, on_failure: Callable[[], None]
    ) -> None:
        self._sink = sink
        self._on_failure = on_failure

    def append(self, event: GovernanceEvent) -> None:
        try:
            self._sink.append(event)
        except Exception:
            self._on_failure()
            raise


class GovernanceAuditSink:
    """Persist governance events locally and to the immutable evidence boundary."""

    def __init__(
        self,
        control_store: GovernanceEventAppender,
        immutable_sink: ImmutableAuditSink | None,
    ) -> None:
        self._control_store = control_store
        self._immutable_sink = immutable_sink

    def append(self, event: GovernanceEvent) -> None:
        self._control_store.append(event)
        if self._immutable_sink is not None:
            self._immutable_sink.append(event)


def immutable_audit_payload(event: GovernanceEvent) -> dict[str, Any]:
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
        "occurred_at": event.occurred_at.astimezone(timezone.utc).isoformat(),
    }


def record_credential_rotation(
    appender: GovernanceEventAppender,
    principal: Principal,
    *,
    credential_reference: str,
    rotated_at: datetime | None = None,
) -> GovernanceEvent:
    """Append a redacted credential-rotation event; never the secret value."""

    if not isinstance(credential_reference, str) or not credential_reference.strip():
        raise ValueError("credential_reference must be a non-empty string")
    reference = credential_reference.strip()
    if len(reference) > 512 or any(
        ord(character) < 32 or ord(character) == 127 for character in reference
    ):
        raise ValueError("credential_reference must be bounded text")
    timestamp = rotated_at or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        raise ValueError("rotated_at must include timezone information")
    event = GovernanceEvent(
        org_id=principal.org_id,
        event_type="credential.rotated",
        actor_user_id=principal.user_id,
        decision="allow",
        reason="Credential rotated.",
        capability="credential.rotation",
        payload={
            "credential_reference": reference,
            "rotated_at": timestamp.astimezone(timezone.utc).isoformat(),
        },
    )
    appender.append(event)
    return event


def _raise_immutable_delivery_error(
    client: Any,
    bucket: str,
    key: str,
    evidence_hash: str,
    error: Exception,
) -> None:
    from botocore.exceptions import BotoCoreError, ClientError

    if isinstance(error, ClientError) and error.response.get("Error", {}).get(
        "Code"
    ) in {"PreconditionFailed", "412"}:
        try:
            existing = client.head_object(Bucket=bucket, Key=key)
        except (BotoCoreError, ClientError) as head_error:
            raise ImmutableAuditDeliveryError(
                "Immutable audit evidence already exists but could not be verified."
            ) from head_error
        if existing.get("Metadata", {}).get("evidence-sha256") == evidence_hash:
            return
    if isinstance(error, (BotoCoreError, ClientError)):
        raise ImmutableAuditDeliveryError(
            "Immutable audit evidence delivery failed."
        ) from error
    raise error


def persist_kernel_audit(
    control_store: GovernanceEventAppender,
    event: AuditEvent,
) -> None:
    """Persist kernel security events in the durable governance ledger."""

    payload = dict(event.payload)
    payload.update(
        {
            "database_id": event.database_id,
            "query_hash": event.query_hash,
            "agent_id": event.agent_id,
            "occurred_at": event.occurred_at.isoformat(),
        }
    )
    control_store.append(
        GovernanceEvent(
            org_id=event.org_id,
            event_type=f"kernel.{event.event_type}",
            actor_user_id=event.user_id,
            decision=event.decision,
            reason=event.reason,
            task_id=event.task_id,
            capability=event.capability,
            payload=payload,
            occurred_at=event.occurred_at,
        )
    )
