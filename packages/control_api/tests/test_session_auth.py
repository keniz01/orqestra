import pytest

from control_api.session_auth import (
    SessionPrincipalResolver,
    SessionSecurityConfiguration,
    clear_session_cookie_headers,
    session_cookie_headers,
)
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


def setup_session() -> tuple[OpaqueSessionStore, SessionSecurityConfiguration, str]:
    store = OpaqueSessionStore(FakeBackend())
    configuration = SessionSecurityConfiguration(
        secure_cookies=True,
        allowed_origins=("https://app.example.test",),
        session_cookie_name="__Host-orqestra_session",
        csrf_cookie_name="__Host-orqestra_csrf",
    )
    session_id, record = store.create(
        Principal(user_id="user-1", org_id="org-1", roles=frozenset({"viewer"})),
        access_token="server-token",
        csrf_token="csrf-1",
    )
    session_cookie, csrf_cookie = session_cookie_headers(
        session_id,
        record,
        configuration,
        max_age=3600,
    )
    return store, configuration, f"{session_cookie}; {csrf_cookie}"


def test_session_principal_requires_csrf_for_state_changes():
    store, configuration, cookies = setup_session()
    resolver = SessionPrincipalResolver(store, configuration)
    environ = {
        "REQUEST_METHOD": "POST",
        "HTTP_COOKIE": cookies,
        "HTTP_ORIGIN": "https://app.example.test",
        "HTTP_X_REQUESTED_WITH": "XMLHttpRequest",
        "HTTP_X_CSRF_TOKEN": "csrf-1",
    }

    principal = resolver.resolve(environ)

    assert principal.org_id == "org-1"
    assert principal.roles == frozenset({"viewer"})


@pytest.mark.parametrize(
    "changes",
    [
        {"HTTP_X_CSRF_TOKEN": "wrong"},
        {"HTTP_ORIGIN": "https://attacker.example.test"},
        {"HTTP_X_REQUESTED_WITH": "fetch"},
        {"HTTP_SEC_FETCH_SITE": "cross-site"},
    ],
)
def test_session_principal_rejects_cross_site_or_invalid_csrf(changes):
    store, configuration, cookies = setup_session()
    resolver = SessionPrincipalResolver(store, configuration)
    environ = {
        "REQUEST_METHOD": "POST",
        "HTTP_COOKIE": cookies,
        "HTTP_ORIGIN": "https://app.example.test",
        "HTTP_X_REQUESTED_WITH": "XMLHttpRequest",
        "HTTP_X_CSRF_TOKEN": "csrf-1",
        **changes,
    }

    with pytest.raises(PermissionError, match="CSRF"):
        resolver.resolve(environ)


def test_session_principal_accepts_same_origin_referer_with_path():
    store, configuration, cookies = setup_session()
    resolver = SessionPrincipalResolver(store, configuration)
    environ = {
        "REQUEST_METHOD": "POST",
        "HTTP_COOKIE": cookies,
        "HTTP_REFERER": "https://app.example.test/workspaces/current",
        "HTTP_X_REQUESTED_WITH": "XMLHttpRequest",
        "HTTP_X_CSRF_TOKEN": "csrf-1",
    }

    assert resolver.resolve(environ).user_id == "user-1"


def test_production_cannot_disable_secure_session_cookies(monkeypatch):
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", "production")
    monkeypatch.setenv("ORQESTRA_SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("ORQESTRA_ALLOWED_ORIGINS", "https://app.example.test")

    with pytest.raises(RuntimeError, match="Secure cookies"):
        SessionSecurityConfiguration.from_environment()


def test_production_rejects_insecure_allowed_origins(monkeypatch):
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", "production")
    monkeypatch.setenv("ORQESTRA_ALLOWED_ORIGINS", "http://app.example.test")

    with pytest.raises(RuntimeError, match="HTTPS"):
        SessionSecurityConfiguration.from_environment()


def test_session_cookie_headers_are_host_only_and_secure():
    store, configuration, cookies = setup_session()
    del cookies
    session_id, record = store.create(
        Principal(user_id="user-1", org_id="org-1"),
        access_token="server-token",
    )

    session_cookie, csrf_cookie = session_cookie_headers(
        session_id,
        record,
        configuration,
        max_age=3600,
    )

    assert "__Host-" in session_cookie
    assert "HttpOnly" in session_cookie
    assert "Secure" in session_cookie
    assert "Domain=" not in session_cookie
    assert "HttpOnly" not in csrf_cookie
    assert clear_session_cookie_headers(configuration)[0].endswith("Secure")
