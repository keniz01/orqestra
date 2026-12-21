from __future__ import annotations

import os
from uuid import uuid4

import pytest

from control_api.secrets_rotation import rotate_secret
from execution_kernel import Principal
from governed_orchestrator import PostgresControlPlaneStore


def _endpoint() -> str:
    value = os.environ.get("ORQESTRA_TEST_SECRETS_ENDPOINT")
    if not value:
        pytest.skip("A local secret manager endpoint is not configured.")
    return value


def _dsn() -> str:
    value = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not value:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    return value


def test_live_secret_rotation_updates_the_secret_and_records_evidence():
    import boto3

    client = boto3.client(
        "secretsmanager",
        endpoint_url=_endpoint(),
        region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
    )
    name = f"connectors/org-1/rotation-drill-{uuid4().hex}"
    client.create_secret(Name=name, SecretString="initial")
    try:
        store = PostgresControlPlaneStore(_dsn())
        principal = Principal(user_id="ops-1", org_id="org-1")

        result = rotate_secret(
            client,
            store,
            principal,
            credential_reference=name,
            new_value='{"password":"rotated"}',
        )

        assert (
            client.get_secret_value(SecretId=name)["SecretString"]
            == '{"password":"rotated"}'
        )
        events = store.events_for(principal, limit=10)
        recorded = [event for event in events if event.event_id == result.event_id]
        assert recorded
        assert recorded[0].event_type == "credential.rotated"
        assert recorded[0].payload["credential_reference"] == name
    finally:
        client.delete_secret(SecretId=name, ForceDeleteWithoutRecovery=True)
