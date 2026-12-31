from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from control_api.oidc_client import (
    AuthlibOidcClient,
    OidcClientConfiguration,
    OidcStateStore,
    TenantIssuer,
    _parse_role_mappings,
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
    claims: dict[str, object] = {
        "sub": "user-1",
        "https://app.secure-db-access-gateway.org/tenant_id": "org-1",
        "roles": ["viewer"],
        "email": "user@example.test",
    }

    def __init__(self, *args, **kwargs):
        del args
        self.metadata = kwargs["server_metadata"]
        self.calls: list[tuple[str, str]] = []

    @staticmethod
    def _base_url(url: str) -> str:
        return (
            "https://id-b.example.test"
            if "realm-b" in url
            else "https://id.example.test"
        )

    def request(self, method, url, **kwargs):
        del kwargs
        self.calls.append((method, url))
        base = self._base_url(url)
        return Response(
            {
                "authorization_endpoint": f"{base}/authorize",
                "token_endpoint": f"{base}/token",
                "jwks_uri": f"{base}/certs",
            }
        )

    def create_authorization_url(self, url, **params):
        query = "&".join(f"{key}={value}" for key, value in params.items())
        return f"{url}?{query}", params["state"]

    def fetch_token(self, url, **kwargs):
        assert url.endswith("/token")
        assert kwargs["state"]
        return {"access_token": "server-token", "id_token": "validated-by-authlib"}

    def parse_id_token(self, token, *, nonce):
        assert token["id_token"] == "validated-by-authlib"
        return dict(type(self).claims)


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


def test_oidc_claim_resolution_prefers_an_exact_flat_claim():
    principal = _principal_from_claims(
        {
            "sub": "user-1",
            "https://app.secure-db-access-gateway.org/tenant_id": "flat-org",
            "https://app": {
                "secure-db-access-gateway": {"org/tenant_id": "nested-org"},
            },
            "roles": ["viewer"],
        },
        configuration(),
    )

    assert principal is not None
    assert principal.org_id == "flat-org"


@pytest.mark.parametrize(
    "claims",
    [
        {
            "sub": "user-1",
            "https://app.secure-db-access-gateway.org/tenant_id": "org-1",
        },
        {"sub": "user-1", "roles": ["viewer"]},
        {
            "sub": "user-1",
            "https://app.secure-db-access-gateway.org/tenant_id": {"id": "org-1"},
            "roles": ["viewer"],
        },
        {
            "sub": "user-1",
            "https://app.secure-db-access-gateway.org/tenant_id": "org-1",
            "roles": {"name": "viewer"},
        },
        {
            "sub": "user-1",
            "https://app.secure-db-access-gateway.org/tenant_id": "org-1",
            "roles": ["viewer", {"name": "admin"}],
        },
    ],
)
def test_oidc_claims_fail_closed_for_missing_or_malformed_claims(claims):
    assert _principal_from_claims(claims, configuration()) is None


def test_oidc_claims_do_not_fallback_to_unconfigured_roles_claim():
    config = OidcClientConfiguration(
        issuer=configuration().issuer,
        client_id=configuration().client_id,
        client_secret=configuration().client_secret,
        redirect_uri=configuration().redirect_uri,
        roles_claim="https://issuer.example/roles",
    )
    assert _principal_from_claims(
        {
            "sub": "user-1",
            "https://app.secure-db-access-gateway.org/tenant_id": "org-1",
            "roles": ["viewer"],
        },
        config,
    ) is None


def test_oidc_claims_support_configured_flat_and_nested_role_claims():
    config = OidcClientConfiguration(
        issuer=configuration().issuer,
        client_id=configuration().client_id,
        client_secret=configuration().client_secret,
        redirect_uri=configuration().redirect_uri,
        tenant_claim="tenant",
        roles_claim="https://issuer.example/roles",
    )

    flat = _principal_from_claims(
        {
            "sub": "user-1",
            "tenant": "org-1",
            "https://issuer.example/roles": ["Admin"],
        },
        config,
    )
    nested = _principal_from_claims(
        {
            "sub": "user-1",
            "tenant": "org-1",
            "https://issuer": {"example/roles": ["Viewer"]},
        },
        config,
    )

    assert flat is not None and flat.roles == frozenset({"admin"})
    assert nested is not None and nested.roles == frozenset({"viewer"})


def test_oidc_claims_use_server_owned_group_to_role_mappings():
    config = OidcClientConfiguration(
        issuer=configuration().issuer,
        client_id=configuration().client_id,
        client_secret=configuration().client_secret,
        redirect_uri=configuration().redirect_uri,
        role_mappings={"analytics-admins": "admin", "analysts": "viewer"},
    )
    principal = _principal_from_claims(
        {
            "sub": "user-1",
            "https://app.secure-db-access-gateway.org/tenant_id": "org-1",
            "groups": ["analytics-admins", "unmapped"],
        },
        config,
    )

    assert principal is not None
    assert principal.roles == frozenset({"admin"})


def test_oidc_claim_mapping_rejects_invalid_and_conflicting_configuration():
    with pytest.raises(ValueError, match="non-empty"):
        OidcClientConfiguration(
            issuer=configuration().issuer,
            client_id=configuration().client_id,
            client_secret=configuration().client_secret,
            redirect_uri=configuration().redirect_uri,
            role_mappings={"": "viewer"},
        )
    with pytest.raises(ValueError, match="duplicate key"):
        _parse_role_mappings('{"analysts":"viewer","analysts":"admin"}')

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


def tenant_configuration() -> OidcClientConfiguration:
    return OidcClientConfiguration(
        issuer="https://id.example.test/realms/orqestra",
        client_id="orqestra-api",
        client_secret="server-secret",
        redirect_uri="https://app.example.test/auth/callback",
        tenants=(
            TenantIssuer(
                "org-1",
                "https://id.example.test/realms/orqestra",
                "orqestra-api",
                "secret-a",
            ),
            TenantIssuer(
                "org-2",
                "https://id-b.example.test/realms/realm-b",
                "orqestra-api-b",
                "secret-b",
            ),
        ),
    )


def test_tenant_registry_routes_each_tenant_to_its_registered_issuer():
    state_store = OidcStateStore(FakeBackend())
    client = AuthlibOidcClient(tenant_configuration(), session_factory=FakeSession)

    authorization = client.begin(state_store, tenant_id="org-2")

    assert authorization.url.startswith("https://id-b.example.test/authorize")


def test_tenant_registry_completes_login_for_the_bound_tenant():
    state_store = OidcStateStore(FakeBackend())
    client = AuthlibOidcClient(tenant_configuration(), session_factory=FakeSession)
    authorization = client.begin(state_store, tenant_id="org-1")
    state = parse_qs(urlparse(authorization.url).query)["state"][0]

    principal, access_token = client.complete(
        "https://app.example.test/auth/callback?code=code&state=" + state,
        state=state,
        state_store=state_store,
    )

    assert principal.org_id == "org-1"
    assert access_token == "server-token"


def test_tenant_registry_rejects_a_claim_for_another_tenant():
    state_store = OidcStateStore(FakeBackend())
    client = AuthlibOidcClient(tenant_configuration(), session_factory=FakeSession)
    authorization = client.begin(state_store, tenant_id="org-2")
    state = parse_qs(urlparse(authorization.url).query)["state"][0]

    with pytest.raises(PermissionError, match="does not match"):
        client.complete(
            "https://app.example.test/auth/callback?code=code&state=" + state,
            state=state,
            state_store=state_store,
        )


def test_tenant_registry_rejects_unknown_or_missing_tenant():
    state_store = OidcStateStore(FakeBackend())
    client = AuthlibOidcClient(tenant_configuration(), session_factory=FakeSession)

    with pytest.raises(PermissionError, match="tenant"):
        client.begin(state_store)
    with pytest.raises(PermissionError, match="no registered identity provider"):
        client.begin(state_store, tenant_id="org-unknown")


def test_tenant_registry_parses_environment_json(monkeypatch):
    _set_oidc_environment(
        monkeypatch,
        issuer="https://id.example.test/realms/orqestra",
        redirect_uri="https://app.example.test/auth/callback",
    )
    monkeypatch.setenv(
        "ORQESTRA_OIDC_TENANTS",
        '{"tenants": ['
        '{"tenant_id": "org-1", "issuer": "https://id.example.test/realms/orqestra", '
        '"client_id": "orqestra-api", "client_secret": "secret-a"}, '
        '{"tenant_id": "org-2", "issuer": "https://id-b.example.test/realms/realm-b", '
        '"client_id": "orqestra-api-b", "client_secret": "secret-b"}]}',
    )

    configuration = OidcClientConfiguration.from_environment()

    assert configuration.tenant_ids == ("org-1", "org-2")


def test_tenant_registry_rejects_duplicate_or_insecure_issuers(monkeypatch):
    _set_oidc_environment(
        monkeypatch,
        issuer="https://id.example.test/realms/orqestra",
        redirect_uri="https://app.example.test/auth/callback",
    )
    duplicate = (
        '{"tenants": ['
        '{"tenant_id": "org-1", "issuer": "https://id.example.test/realms/orqestra", '
        '"client_id": "orqestra-api", "client_secret": "secret-a"}, '
        '{"tenant_id": "org-1", "issuer": "https://id-b.example.test/realms/realm-b", '
        '"client_id": "orqestra-api-b", "client_secret": "secret-b"}]}'
    )
    monkeypatch.setenv("ORQESTRA_OIDC_TENANTS", duplicate)
    with pytest.raises(ValueError, match="unique"):
        OidcClientConfiguration.from_environment()

    insecure = duplicate.replace('"tenant_id": "org-1", "issuer": "https://id-b', '"tenant_id": "org-2", "issuer": "http://id-b')
    monkeypatch.setenv("ORQESTRA_OIDC_TENANTS", insecure)
    with pytest.raises(ValueError, match="HTTPS"):
        OidcClientConfiguration.from_environment()
