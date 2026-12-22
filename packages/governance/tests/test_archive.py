from __future__ import annotations

from typing import Any

import pytest
from botocore.exceptions import ClientError
from execution_kernel import Principal
from governance.archive import (
    ArchiveAccessDenied,
    ArchiveError,
    S3ObjectLockArchive,
)


class FakeS3:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.status = "OFF"
        self.failure: Exception | None = None

    def put_object_legal_hold(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("put", kwargs))
        if self.failure is not None:
            raise self.failure
        self.status = kwargs["LegalHold"]["Status"]
        return {}

    def get_object_legal_hold(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("get", kwargs))
        return {"LegalHold": {"Status": self.status}}


class FakeAuditor:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def append(self, event: Any) -> None:
        self.events.append(event)


def admin(org_id: str = "org-1") -> Principal:
    return Principal(
        user_id="admin-1",
        org_id=org_id,
        roles=frozenset({"archive_admin"}),
    )


def archive() -> tuple[S3ObjectLockArchive, FakeS3, FakeAuditor]:
    client = FakeS3()
    return (
        S3ObjectLockArchive(client, "evidence-bucket"),
        client,
        FakeAuditor(),
    )


def test_legal_hold_create_and_release_are_applied_and_audited():
    service, client, auditor = archive()
    key = "orqestra-archive/org-1/2026/evidence.json"

    service.apply_legal_hold(admin(), key, reason="litigation", auditor=auditor)
    assert client.status == "ON"
    service.release_legal_hold(admin(), key, reason="matter closed", auditor=auditor)
    assert client.status == "OFF"

    assert [event.decision for event in auditor.events] == ["ON", "OFF"]
    assert all(event.event_type == "archive.legal_hold" for event in auditor.events)
    assert all(event.org_id == "org-1" for event in auditor.events)


def test_legal_hold_requires_an_authorized_role():
    service, client, auditor = archive()
    viewer = Principal(
        user_id="viewer-1",
        org_id="org-1",
        roles=frozenset({"viewer"}),
    )

    with pytest.raises(ArchiveAccessDenied, match="may not administer"):
        service.release_legal_hold(
            viewer,
            "orqestra-archive/org-1/evidence.json",
            reason="no authority",
            auditor=auditor,
        )

    assert client.calls == []
    assert auditor.events == []


def test_legal_hold_is_scoped_to_the_principal_tenant():
    service, client, auditor = archive()

    with pytest.raises(ArchiveAccessDenied, match="another tenant"):
        service.apply_legal_hold(
            admin("org-2"),
            "orqestra-archive/org-1/evidence.json",
            reason="cross tenant",
            auditor=auditor,
        )

    assert client.calls == []
    assert auditor.events == []


def test_legal_hold_rejects_path_traversal_and_empty_reasons():
    service, client, auditor = archive()
    key = "orqestra-archive/org-1/../org-2/evidence.json"

    with pytest.raises(ArchiveAccessDenied, match="not tenant-scoped"):
        service.apply_legal_hold(admin(), key, reason="traversal", auditor=auditor)
    with pytest.raises(ValueError, match="reason"):
        service.apply_legal_hold(
            admin(),
            "orqestra-archive/org-1/evidence.json",
            reason="  ",
            auditor=auditor,
        )

    assert client.calls == []


def test_legal_hold_backend_failures_are_wrapped_and_not_audited():
    service, client, auditor = archive()
    client.failure = ClientError(
        {"Error": {"Code": "InternalError", "Message": "boom"}},
        "PutObjectLegalHold",
    )

    with pytest.raises(ArchiveError, match="put_object_legal_hold"):
        service.apply_legal_hold(
            admin(),
            "orqestra-archive/org-1/evidence.json",
            reason="litigation",
            auditor=auditor,
        )

    assert auditor.events == []
