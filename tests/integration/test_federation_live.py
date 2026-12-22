from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import requests

from control_api.oidc_client import (
    AuthlibOidcClient,
    OidcClientConfiguration,
    TenantIssuer,
)

_TEST_USERS = {"org-1": "orqestra-test", "org-2": "orqestra-test-b"}


def _tenants_file() -> Path:
    value = os.environ.get("ORQESTRA_TEST_OIDC_TENANTS_FILE")
    if not value:
        pytest.skip("ORQESTRA_TEST_OIDC_TENANTS_FILE is not configured.")
    return Path(value)


def _user_password() -> str:
    value = os.environ.get("ORQESTRA_TEST_OIDC_USER_PASSWORD_FILE")
    if not value:
        pytest.skip("ORQESTRA_TEST_OIDC_USER_PASSWORD_FILE is not configured.")
    password = Path(value).read_text(encoding="utf-8").strip()
    if not password:
        pytest.skip("The OIDC test user password file is empty.")
    return password


def _tenants() -> tuple[TenantIssuer, ...]:
    data = json.loads(_tenants_file().read_text(encoding="utf-8"))
    tenants = tuple(
        TenantIssuer(
            tenant_id=entry["tenant_id"],
            issuer=entry["issuer"],
            client_id=entry["client_id"],
            client_secret=entry["client_secret"],
        )
        for entry in data["tenants"]
    )
    if len(tenants) < 2:
        pytest.skip("At least two tenants are required for federation tests.")
    return tenants


def _configuration(
    tenants: tuple[TenantIssuer, ...] | None = None,
) -> OidcClientConfiguration:
    resolved = tenants or _tenants()
    first = resolved[0]
    return OidcClientConfiguration(
        issuer=first.issuer,
        client_id=first.client_id,
        client_secret=first.client_secret,
        redirect_uri="http://localhost:8080/auth/callback",
        tenants=resolved,
    )


def _discovery(issuer: str) -> dict[str, object]:
    response = requests.get(
        issuer.rstrip("/") + "/.well-known/openid-configuration",
        timeout=10,
    )
    response.raise_for_status()
    return response.json()


def _id_token(tenant: TenantIssuer) -> str:
    discovery = _discovery(tenant.issuer)
    token_endpoint = str(discovery["token_endpoint"])
    response = requests.post(
        token_endpoint,
        auth=(tenant.client_id, tenant.client_secret),
        data={
            "grant_type": "password",
            "username": _TEST_USERS[tenant.tenant_id],
            "password": _user_password(),
            "scope": "openid",
        },
        timeout=10,
    )
    response.raise_for_status()
    token = response.json().get("id_token")
    assert isinstance(token, str) and token
    return token


def test_each_tenant_authenticates_against_its_own_issuer():
    client = AuthlibOidcClient(_configuration())

    for tenant in _tenants():
        claims = client.validate_id_token(tenant.tenant_id, _id_token(tenant))
        assert claims["iss"] == tenant.issuer


def test_token_from_another_issuer_is_rejected():
    tenants = _tenants()
    client = AuthlibOidcClient(_configuration(tenants))
    first, second = tenants[0], tenants[1]

    with pytest.raises(PermissionError, match="OIDC ID token is invalid"):
        client.validate_id_token(second.tenant_id, _id_token(first))
    with pytest.raises(PermissionError, match="OIDC ID token is invalid"):
        client.validate_id_token(first.tenant_id, _id_token(second))


def test_registered_issuer_with_a_mismatched_tenant_claim_is_rejected():
    tenants = _tenants()
    first = tenants[0]
    misregistered = (
        TenantIssuer(
            tenant_id="org-2",
            issuer=first.issuer,
            client_id=first.client_id,
            client_secret=first.client_secret,
        ),
    )
    client = AuthlibOidcClient(_configuration(misregistered))

    with pytest.raises(PermissionError, match="does not match"):
        client.validate_id_token("org-2", _id_token(first))


def test_unknown_tenant_is_rejected():
    tenants = _tenants()
    client = AuthlibOidcClient(_configuration(tenants))

    with pytest.raises(PermissionError, match="registered identity provider"):
        client.validate_id_token("org-unknown", _id_token(tenants[0]))


def test_tampered_token_is_rejected():
    tenant = _tenants()[0]
    client = AuthlibOidcClient(_configuration())
    header, payload, signature = _id_token(tenant).split(".")
    tampered = payload[:-4] + ("AAAA" if payload[-4:] != "AAAA" else "BBBB")

    with pytest.raises(PermissionError, match="OIDC ID token is invalid"):
        client.validate_id_token(tenant.tenant_id, f"{header}.{tampered}.{signature}")
