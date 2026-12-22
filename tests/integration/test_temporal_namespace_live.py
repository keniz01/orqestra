from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path

import pytest
from temporalio.client import Client, TLSConfig
from temporalio.service import RPCError


def _setting(name: str, default: str | None = None) -> str:
    value = os.environ.get(name) or default
    if not value:
        pytest.skip(f"{name} is not configured.")
    return value


def _client(namespace: str) -> Client:
    address = _setting("ORQESTRA_TEST_TEMPORAL_ADDRESS")
    ca = Path(_setting("ORQESTRA_TEST_TEMPORAL_CA_FILE")).read_bytes()

    async def connect() -> Client:
        return await Client.connect(
            address,
            namespace=namespace,
            tls=TLSConfig(server_root_ca_cert=ca, domain="localhost"),
        )

    return asyncio.run(connect())


def test_workflow_executions_are_isolated_between_namespaces():
    staging_namespace = _setting(
        "ORQESTRA_TEST_TEMPORAL_NAMESPACE", "orqestra-staging"
    )
    other_namespace = _setting(
        "ORQESTRA_TEST_TEMPORAL_OTHER_NAMESPACE", "default"
    )
    staging = _client(staging_namespace)
    other = _client(other_namespace)
    workflow_id = f"namespace-isolation-{uuid.uuid4()}"

    async def run() -> None:
        handle = await staging.start_workflow(
            "NamespaceIsolationProbe",
            None,
            id=workflow_id,
            task_queue="orqestra-governed-read",
        )
        try:
            description = await handle.describe()
            assert description.namespace == staging_namespace
            with pytest.raises(RPCError):
                await other.get_workflow_handle(workflow_id).describe()
        finally:
            await handle.terminate()

    asyncio.run(run())
