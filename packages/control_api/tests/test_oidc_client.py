from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from control_api.oidc_client import (
    AuthlibOidcClient,
    OidcClientConfiguration,
    OidcStateStore,
    _principal_from_claims,
)
from execution_kernel import Principal


class FakeBackend:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def setex(self, key: str, ttl_seconds: int, value: str) -> None:
        del ttl_seconds
        self.values[key] = value

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def getdel(self, key: str) -> str | None:
        return self.values.pop(key, None)

    def delete(self, key: str) -> None:
        self.values.pop(key, None)

    def check_ready(self) -> bool:
        return True


class Response:
    def __init__(self, value: dict[str, str]) -> None:
        self.value = value

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, str]:
        return self.value


class FakeSession:
    def __init__(self, *args, **kwargs):
        del args
        self.metadata = kwargs["server_metadata"]
        self.calls: list[tuple[str, str]] = []

    def request(self, method, url, **kwargs):
        del kwargs
        self.calls.append((method, url))
        return Response(
            {
                "authorization_endpoint": "https://id.example.test/authorize",
                "token_endpoint": "https://id.example.test/token",
                "jwks_uri": "https://id.example.test/certs",
            }
        )

    def create_authorization_url(self, url, **params):
        query = "&".join(f"{key}={value}" for key, value in params.items())
        return f"{url}?{query}", params["state"]

    def fetch_token(self, url, **kwargs):
        assert url == "https://id.example.test/token"
        assert kwargs["state"]
        return {"access_token": "server-token", "id_token": "validated-by-authlib"}

    def parse_id_token(self, token, *, nonce):
        assert token["id_token"] == "validated-by-authlib"
        assert nonce
        return {
            "sub": "user-1",
            "https://app.secure-db-access-gateway.org/tenant_id": "org-1",
            "roles": ["viewer"],
            "email": "user@example.test",
        }


def configuration() -> OidcClientConfiguration:
    return OidcClientConfiguration(
        issuer="https://id.example.test/realms/orqestra",
        client_id="orqestra-api",
        client_secret="server-secret",
        redirect_uri="https://app.example.test/auth/callback",
    )


def test_oidc_client_uses_authlib_for_authorization_and_claims():
    backend = FakeBackend()
    state_store = OidcStateStore(backend)
    client = AuthlibOidcClient(configuration(), session_factory=FakeSession)

    authorization = client.begin(state_store)
    state = parse_qs(urlparse(authorization.url).query)["state"][0]
    principal, access_token = client.complete(
        "https://app.example.test/auth/callback?code=code&state=" + state,
        state=state,
        state_store=state_store,
    )

    assert principal == Principal(
        user_id="user-1",
        org_id="org-1",
        roles=frozenset({"viewer"}),
        attributes={"email": "user@example.test"},
    )
    assert access_token == "server-token"
    assert state_store.consume(state) is None


def test_oidc_client_rejects_replayed_or_unknown_state():
    state_store = OidcStateStore(FakeBackend())
    client = AuthlibOidcClient(configuration(), session_factory=FakeSession)

    with pytest.raises(PermissionError, match="state"):
        client.complete(
            "https://app.example.test/auth/callback?code=code&state=unknown",
            state="unknown",
            state_store=state_store,
        )


def test_oidc_client_accepts_dotted_claims_serialized_as_nested_objects():
    principal = _principal_from_claims(
        {
            "sub": "user-1",
            "https://app": {
                "secure-db-access-gateway": {"org/tenant_id": "org-1"},
                "read-only-database-explorer": {"org/roles": ["viewer"]},
            },
        },
        configuration(),
    )

    assert principal == Principal(
        user_id="user-1",
        org_id="org-1",
        roles=frozenset({"viewer"}),
        attributes={
            "https://app": {
                "secure-db-access-gateway": {"org/tenant_id": "org-1"},
                "read-only-database-explorer": {"org/roles": ["viewer"]},
            }
        },
    )


def _set_oidc_environment(monkeypatch, *, issuer: str, redirect_uri: str) -> None:
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", "production")
    monkeypatch.setenv("ORQESTRA_OIDC_ISSUER", issuer)
    monkeypatch.setenv("ORQESTRA_OIDC_CLIENT_ID", "orqestra-api")
    monkeypatch.setenv("ORQESTRA_OIDC_CLIENT_SECRET", "server-secret")
    monkeypatch.setenv("ORQESTRA_OIDC_REDIRECT_URI", redirect_uri)


@pytest.mark.parametrize(
    ("issuer", "redirect_uri", "setting"),
    [
        (
            "http://id.example.test/realms/orqestra",
            "https://app.example.test/auth/callback",
            "ORQESTRA_OIDC_ISSUER",
        ),
        (
            "https://id.example.test/realms/orqestra",
            "http://app.example.test/auth/callback",
            "ORQESTRA_OIDC_REDIRECT_URI",
        ),
    ],
)
def test_production_oidc_configuration_rejects_insecure_urls(
    monkeypatch,
    issuer: str,
    redirect_uri: str,
    setting: str,
):
    _set_oidc_environment(
        monkeypatch,
        issuer=issuer,
        redirect_uri=redirect_uri,
    )

    with pytest.raises(ValueError, match=f"{setting} must use an HTTPS URL"):
        OidcClientConfiguration.from_environment()


def test_production_oidc_configuration_accepts_https_urls(monkeypatch):
    _set_oidc_environment(
        monkeypatch,
        issuer="https://id.example.test/realms/orqestra",
        redirect_uri="https://app.example.test/auth/callback",
    )

    configuration = OidcClientConfiguration.from_environment()

    assert configuration.issuer == "https://id.example.test/realms/orqestra"
    assert configuration.redirect_uri == "https://app.example.test/auth/callback"


def test_oidc_configuration_defaults_claim_names_when_env_unset(monkeypatch):
    _set_oidc_environment(
        monkeypatch,
        issuer="https://id.example.test/realms/orqestra",
        redirect_uri="https://app.example.test/auth/callback",
    )
    monkeypatch.delenv("ORQESTRA_OIDC_TENANT_CLAIM", raising=False)
    monkeypatch.delenv("ORQESTRA_OIDC_TENANT_CLAIM_FILE", raising=False)
    monkeypatch.delenv("ORQESTRA_OIDC_ROLES_CLAIM", raising=False)
    monkeypatch.delenv("ORQESTRA_OIDC_ROLES_CLAIM_FILE", raising=False)

    configuration = OidcClientConfiguration.from_environment()

    assert (
        configuration.tenant_claim
        == "https://app.secure-db-access-gateway.org/tenant_id"
    )
    assert (
        configuration.roles_claim
        == "https://app.read-only-database-explorer.org/roles"
    )
    assert isinstance(configuration.tenant_claim, str)
    assert isinstance(configuration.roles_claim, str)
