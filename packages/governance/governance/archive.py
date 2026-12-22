"""Tenant-scoped legal-hold administration for the archive evidence boundary."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .models import GovernanceEvent
from .submission import GovernanceEventAppender

LEGAL_HOLD_ROLES = frozenset({"admin", "archive_admin"})


class ArchivePrincipal(Protocol):
    """The authenticated attributes archive administration depends on."""

    user_id: str
    org_id: str
    roles: frozenset[str]


class ArchiveError(RuntimeError):
    """Raised when the archive backend cannot complete an operation."""


class ArchiveAccessDenied(PermissionError):
    """Raised when a principal may not administer an archive object."""


@dataclass(frozen=True, slots=True)
class S3ObjectLockArchive:
    """S3 Object Lock legal-hold operations scoped to one tenant prefix."""

    client: Any
    bucket: str
    prefix: str = "orqestra-archive"

    def __post_init__(self) -> None:
        if not self.bucket.strip():
            raise ValueError("Archive bucket must not be empty.")
        if not self.prefix.strip() or self.prefix.startswith("/"):
            raise ValueError("Archive prefix must be relative and non-empty.")

    @classmethod
    def from_environment(
        cls,
        *,
        bucket: str,
        prefix: str = "orqestra-archive",
        endpoint_url: str | None = None,
        region_name: str = "us-east-1",
    ) -> S3ObjectLockArchive:
        import boto3

        return cls(
            boto3.client(
                "s3",
                endpoint_url=endpoint_url or None,
                region_name=region_name,
            ),
            bucket,
            prefix.rstrip("/"),
        )

    def tenant_prefix(self, org_id: str) -> str:
        return f"{self.prefix}/{org_id}/"

    def apply_legal_hold(
        self,
        principal: ArchivePrincipal,
        key: str,
        *,
        reason: str,
        auditor: GovernanceEventAppender,
    ) -> None:
        self._set_legal_hold(
            principal,
            key,
            status="ON",
            reason=reason,
            auditor=auditor,
        )

    def release_legal_hold(
        self,
        principal: ArchivePrincipal,
        key: str,
        *,
        reason: str,
        auditor: GovernanceEventAppender,
    ) -> None:
        self._set_legal_hold(
            principal,
            key,
            status="OFF",
            reason=reason,
            auditor=auditor,
        )

    def legal_hold_status(self, principal: ArchivePrincipal, key: str) -> str:
        self._authorize(principal, key)
        response = self._call(
            "get_object_legal_hold",
            Bucket=self.bucket,
            Key=key,
        )
        legal_hold = response.get("LegalHold", {})
        status = legal_hold.get("Status", "OFF")
        return status if isinstance(status, str) else "OFF"

    def _set_legal_hold(
        self,
        principal: ArchivePrincipal,
        key: str,
        *,
        status: str,
        reason: str,
        auditor: GovernanceEventAppender,
    ) -> None:
        self._authorize(principal, key)
        normalized_reason = reason.strip()
        if not normalized_reason:
            raise ValueError("A legal-hold reason is required.")
        self._call(
            "put_object_legal_hold",
            Bucket=self.bucket,
            Key=key,
            LegalHold={"Status": status},
        )
        auditor.append(
            GovernanceEvent(
                org_id=principal.org_id,
                event_type="archive.legal_hold",
                actor_user_id=principal.user_id,
                decision=status,
                reason=normalized_reason,
                payload={"key": key, "legal_hold": status},
            )
        )

    def _authorize(self, principal: ArchivePrincipal, key: str) -> None:
        if not principal.roles & LEGAL_HOLD_ROLES:
            raise ArchiveAccessDenied(
                "The principal may not administer archive legal holds."
            )
        if not key or ".." in key.split("/"):
            raise ArchiveAccessDenied("The archive key is not tenant-scoped.")
        if not key.startswith(self.tenant_prefix(principal.org_id)):
            raise ArchiveAccessDenied(
                "The archive key belongs to another tenant."
            )

    def _call(self, operation: str, **kwargs: Any) -> Any:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return getattr(self.client, operation)(**kwargs)
        except (BotoCoreError, ClientError) as exc:
            raise ArchiveError(f"Archive {operation} failed.") from exc
