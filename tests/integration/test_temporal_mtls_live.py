from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from temporalio.client import Client, TLSConfig


def _setting(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"{name} is not configured.")
    return value


def _material(name: str) -> bytes:
    return Path(_setting(name)).read_bytes()


def test_temporal_frontend_requires_and_accepts_a_client_certificate():
    address = _setting("ORQESTRA_TEST_TEMPORAL_MTLS_ADDRESS")
    ca = _material("ORQESTRA_TEST_TEMPORAL_MTLS_CA_FILE")
    cert = _material("ORQESTRA_TEST_TEMPORAL_MTLS_CLIENT_CERT_FILE")
    key = _material("ORQESTRA_TEST_TEMPORAL_MTLS_CLIENT_KEY_FILE")

    async def connect(tls: TLSConfig) -> Client:
        return await Client.connect(address, namespace="default", tls=tls)

    with pytest.raises(RuntimeError, match="Failed client connect"):
        asyncio.run(connect(TLSConfig(server_root_ca_cert=ca, domain="localhost")))

    client = asyncio.run(
        connect(
            TLSConfig(
                server_root_ca_cert=ca,
                domain="localhost",
                client_cert=cert,
                client_private_key=key,
            )
        )
    )

    assert isinstance(client, Client)
