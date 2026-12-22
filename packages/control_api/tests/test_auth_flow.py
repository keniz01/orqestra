import pytest

from control_api.auth_flow import OidcSessionAuth
from control_api.oidc_client import AuthorizationRequest
from control_api.session_auth import SessionSecurityConfiguration
from control_api.session_store import OpaqueSessionStore
from execution_kernel import Principal


class FakeBackend:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def setex(self, key: str, ttl_seconds: int, value: str) -> None:
        self.values[key] = value

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def getdel(self, key: str) -> str | None:
        return self.values.pop(key, None)

    def delete(self, key: str) -> None:
        self.values.pop(key, None)

    def check_ready(self) -> bool:
        return True


class FakeClient:
    redirect_uri = "https://app.example.test/auth/callback"

    def __init__(self) -> None:
        self.requested_tenant: str | None = None

    def begin(self, state_store, tenant_id=None):
        self.requested_tenant = tenant_id
        state_store.put("state-1", "nonce-1", tenant_id)
        return AuthorizationRequest(
            url="https://id.example.test/authorize?state=state-1",
            state="state-1",
            nonce="nonce-1",
        )

    def complete(self, callback_url, *, state, state_store):
        assert callback_url.startswith(self.redirect_uri)
        assert state == "state-1"
        consumed = state_store.consume(state)
        assert consumed is not None
        assert consumed.nonce == "nonce-1"
        return Principal("user-1", "org-1", frozenset({"viewer"})), "server-token"


def build_auth() -> OidcSessionAuth:
    store = OpaqueSessionStore(FakeBackend())
    security = SessionSecurityConfiguration(
        secure_cookies=True,
        allowed_origins=("https://app.example.test",),
        session_cookie_name="__Host-orqestra_session",
        csrf_cookie_name="__Host-orqestra_csrf",
    )
    return OidcSessionAuth(FakeClient(), store, security)


def test_oidc_session_auth_binds_state_cookie_and_creates_session():
    auth = build_auth()
    request = auth.begin()

    session_id, record = auth.complete(
        "https://app.example.test/auth/callback?code=code&state=state-1",
        state=request.state,
        state_cookie=request.state,
    )

    assert auth.sessions.load(session_id) == record
    assert "HttpOnly" in auth.state_cookie_header(request.state)
    assert "Secure" in auth.state_cookie_header(request.state)


def test_oidc_session_auth_forwards_the_requested_tenant():
    auth = build_auth()
    client = auth.client
    assert isinstance(client, FakeClient)

    auth.begin("org-2")

    assert client.requested_tenant == "org-2"


def test_oidc_session_auth_rejects_state_cookie_mismatch():
    auth = build_auth()
    auth.begin()

    with pytest.raises(PermissionError, match="state"):
        auth.complete(
            "https://app.example.test/auth/callback?code=code&state=state-1",
            state="state-1",
            state_cookie="attacker-state",
        )
