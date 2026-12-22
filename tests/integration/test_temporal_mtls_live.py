from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from temporalio.client import Client, TLSConfig


def _setting(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"{name} is not configured.")
    return value


def _material(name: str) -> bytes:
    return Path(_setting(name)).read_bytes()


def _connect(
    address: str,
    ca: bytes,
    cert: bytes | None = None,
    key: bytes | None = None,
) -> Client:
    async def connect() -> Client:
        return await Client.connect(
            address,
            namespace="default",
            tls=TLSConfig(
                server_root_ca_cert=ca,
                domain="localhost",
                client_cert=cert,
                client_private_key=key,
            ),
        )

    return asyncio.run(connect())


def _local_ca() -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    ca_file = Path(_setting("ORQESTRA_TEST_TEMPORAL_MTLS_CA_FILE"))
    ca_key_file = Path(
        os.environ.get(
            "ORQESTRA_TEST_TEMPORAL_MTLS_CA_KEY_FILE",
            str(ca_file.with_name("ca.key")),
        )
    )
    certificate = x509.load_pem_x509_certificate(ca_file.read_bytes())
    key = serialization.load_pem_private_key(
        ca_key_file.read_bytes(), password=None
    )
    assert isinstance(key, rsa.RSAPrivateKey)
    return certificate, key


def _issue_client_certificate(
    directory: Path,
    *,
    not_before: datetime,
    not_after: datetime,
    issuer: x509.Certificate | None = None,
    issuer_key: rsa.RSAPrivateKey | None = None,
) -> tuple[bytes, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "orqestra-temporal-client-test")]
    )
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer.subject if issuer else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]),
            critical=False,
        )
    )
    certificate = builder.sign(issuer_key or key, hashes.SHA256())
    cert_pem = certificate.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    (directory / "client.crt").write_bytes(cert_pem)
    (directory / "client.key").write_bytes(key_pem)
    return cert_pem, key_pem


def test_temporal_frontend_requires_and_accepts_a_client_certificate():
    address = _setting("ORQESTRA_TEST_TEMPORAL_MTLS_ADDRESS")
    ca = _material("ORQESTRA_TEST_TEMPORAL_MTLS_CA_FILE")
    cert = _material("ORQESTRA_TEST_TEMPORAL_MTLS_CLIENT_CERT_FILE")
    key = _material("ORQESTRA_TEST_TEMPORAL_MTLS_CLIENT_KEY_FILE")

    with pytest.raises(RuntimeError, match="Failed client connect"):
        _connect(address, ca)

    client = _connect(address, ca, cert, key)

    assert isinstance(client, Client)


def test_expired_client_certificate_is_rejected(tmp_path: Path):
    address = _setting("ORQESTRA_TEST_TEMPORAL_MTLS_ADDRESS")
    ca = _material("ORQESTRA_TEST_TEMPORAL_MTLS_CA_FILE")
    ca_certificate, ca_key = _local_ca()
    now = datetime.now(timezone.utc)
    cert, key = _issue_client_certificate(
        tmp_path,
        not_before=now - timedelta(days=2),
        not_after=now - timedelta(days=1),
        issuer=ca_certificate,
        issuer_key=ca_key,
    )

    with pytest.raises(RuntimeError, match="Failed client connect"):
        _connect(address, ca, cert, key)


def test_rotated_client_certificate_is_accepted(tmp_path: Path):
    address = _setting("ORQESTRA_TEST_TEMPORAL_MTLS_ADDRESS")
    ca = _material("ORQESTRA_TEST_TEMPORAL_MTLS_CA_FILE")
    ca_certificate, ca_key = _local_ca()
    now = datetime.now(timezone.utc)
    cert, key = _issue_client_certificate(
        tmp_path,
        not_before=now - timedelta(hours=1),
        not_after=now + timedelta(days=365),
        issuer=ca_certificate,
        issuer_key=ca_key,
    )

    client = _connect(address, ca, cert, key)

    assert isinstance(client, Client)


def test_client_certificate_from_an_untrusted_ca_is_rejected(tmp_path: Path):
    address = _setting("ORQESTRA_TEST_TEMPORAL_MTLS_ADDRESS")
    ca = _material("ORQESTRA_TEST_TEMPORAL_MTLS_CA_FILE")
    now = datetime.now(timezone.utc)
    cert, key = _issue_client_certificate(
        tmp_path,
        not_before=now - timedelta(hours=1),
        not_after=now + timedelta(days=365),
    )

    with pytest.raises(RuntimeError, match="Failed client connect"):
        _connect(address, ca, cert, key)
