from __future__ import annotations

import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

import boto3
import pytest
from botocore.exceptions import ClientError
from execution_kernel import Principal
from governance.archive import S3ObjectLockArchive

pytestmark = pytest.mark.live


class RecordingAuditor:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def append(self, event: Any) -> None:
        self.events.append(event)


def _endpoint() -> str:
    value = os.environ.get("ORQESTRA_TEST_ARCHIVE_ENDPOINT")
    if not value:
        pytest.skip("ORQESTRA_TEST_ARCHIVE_ENDPOINT is not configured.")
    return value


def _empty_bucket(client: Any, bucket: str) -> None:
    try:
        listed = client.list_object_versions(Bucket=bucket)
        entries = listed.get("Versions", []) + listed.get("DeleteMarkers", [])
        for entry in entries:
            client.delete_object(
                Bucket=bucket,
                Key=entry["Key"],
                VersionId=entry["VersionId"],
            )
        client.delete_bucket(Bucket=bucket)
    except ClientError:
        pass


@pytest.fixture(scope="module")
def archive() -> Iterator[tuple[S3ObjectLockArchive, Any, RecordingAuditor]]:
    client = boto3.client(
        "s3",
        endpoint_url=_endpoint(),
        region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
    )
    bucket = f"orqestra-archive-test-{uuid.uuid4().hex[:12]}"
    client.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)
    service = S3ObjectLockArchive(client, bucket)
    auditor = RecordingAuditor()
    try:
        yield service, client, auditor
    finally:
        _empty_bucket(client, bucket)


def _admin() -> Principal:
    return Principal(
        user_id="admin-1",
        org_id="org-1",
        roles=frozenset({"archive_admin"}),
    )


def test_legal_hold_blocks_version_deletion_until_released(
    archive: tuple[S3ObjectLockArchive, Any, RecordingAuditor],
) -> None:
    service, client, auditor = archive
    principal = _admin()
    key = f"{service.tenant_prefix('org-1')}legal-hold.json"
    version_id = client.put_object(
        Bucket=service.bucket, Key=key, Body=b"evidence"
    )["VersionId"]

    service.apply_legal_hold(principal, key, reason="litigation", auditor=auditor)
    assert service.legal_hold_status(principal, key) == "ON"
    with pytest.raises(ClientError):
        client.delete_object(
            Bucket=service.bucket, Key=key, VersionId=version_id
        )

    service.release_legal_hold(
        principal, key, reason="matter closed", auditor=auditor
    )
    assert service.legal_hold_status(principal, key) == "OFF"
    client.delete_object(Bucket=service.bucket, Key=key, VersionId=version_id)
    assert [event.decision for event in auditor.events] == ["ON", "OFF"]


def test_compliance_retention_cannot_be_deleted_or_shortened(
    archive: tuple[S3ObjectLockArchive, Any, RecordingAuditor],
) -> None:
    service, client, _auditor = archive
    key = f"{service.tenant_prefix('org-1')}retained.json"
    retain_until = datetime.now(timezone.utc) + timedelta(seconds=6)
    version_id = client.put_object(
        Bucket=service.bucket,
        Key=key,
        Body=b"retained",
        ObjectLockMode="COMPLIANCE",
        ObjectLockRetainUntilDate=retain_until,
    )["VersionId"]

    with pytest.raises(ClientError):
        client.delete_object(
            Bucket=service.bucket, Key=key, VersionId=version_id
        )
    with pytest.raises(ClientError):
        client.put_object_retention(
            Bucket=service.bucket,
            Key=key,
            VersionId=version_id,
            Retention={
                "Mode": "COMPLIANCE",
                "RetainUntilDate": retain_until - timedelta(days=1),
            },
        )

    time.sleep(7)
    client.delete_object(Bucket=service.bucket, Key=key, VersionId=version_id)
