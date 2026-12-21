"""Audited secret rotation for connector credentials."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from execution_kernel import Principal
from governance import GovernanceEventAppender

from .audit import record_credential_rotation

MAX_SECRET_VALUE_BYTES = 65_536


class SecretsManagerClient(Protocol):
    """The Secrets Manager operations required by a rotation."""

    def update_secret(self, *, SecretId: str, SecretString: str) -> Mapping[str, Any]:
        ...

    def get_secret_value(self, *, SecretId: str) -> Mapping[str, Any]:
        ...


@dataclass(frozen=True, slots=True)
class RotationResult:
    """Non-sensitive evidence describing a completed rotation."""

    credential_reference: str
    version_id: str | None
    event_id: str


def rotate_secret(
    client: SecretsManagerClient,
    appender: GovernanceEventAppender,
    principal: Principal,
    *,
    credential_reference: str,
    new_value: str,
) -> RotationResult:
    """Write a new secret value, verify it, and append audited evidence."""

    reference = _reference(credential_reference)
    value = _value(new_value)
    updated = client.update_secret(SecretId=reference, SecretString=value)
    readback = client.get_secret_value(SecretId=reference)
    if readback.get("SecretString") != value:
        raise RuntimeError("Secret rotation read-back failed.")
    event = record_credential_rotation(
        appender, principal, credential_reference=reference
    )
    version_id = updated.get("VersionId")
    return RotationResult(
        credential_reference=reference,
        version_id=version_id if isinstance(version_id, str) else None,
        event_id=event.event_id,
    )


def _reference(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("credential_reference must be a non-empty string")
    reference = value.strip()
    if len(reference) > 512 or any(
        ord(character) < 32 or ord(character) == 127 for character in reference
    ):
        raise ValueError("credential_reference must be bounded text")
    return reference


def _value(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("new_value must be a non-empty string")
    if len(value.encode("utf-8")) > MAX_SECRET_VALUE_BYTES:
        raise ValueError("new_value exceeds the maximum size")
    return value
