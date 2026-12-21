import json

import pytest

from execution_kernel import Principal
from control_api.session_store import OpaqueSessionStore


class FakeBackend:
    def __init__(self) -> None:
        self.values: dict[str, tuple[int, str]] = {}

    def setex(self, key: str, ttl_seconds: int, value: str) -> None:
        self.values[key] = (ttl_seconds, value)

    def get(self, key: str) -> str | None:
        value = self.values.get(key)
        return value[1] if value else None

    def getdel(self, key: str) -> str | None:
        value = self.values.pop(key, None)
        return value[1] if value else None

    def delete(self, key: str) -> None:
        self.values.pop(key, None)

    def check_ready(self) -> bool:
        return True


def test_opaque_session_store_keeps_session_state_server_side():
    backend = FakeBackend()
    store = OpaqueSessionStore(backend, ttl_seconds=120)
    principal = Principal(
        user_id="user-1",
        org_id="org-1",
        roles=frozenset({"viewer"}),
        attributes={"email": "user@example.test"},
    )

    session_id, record = store.create(
        principal,
        access_token="server-side-token",
        csrf_token="csrf-1",
    )

    assert len(session_id) > 40
    assert record["access_token"] == "server-side-token"
    assert store.load(session_id) == record
    assert backend.values[next(iter(backend.values))][0] == 120


def test_opaque_session_store_rejects_empty_access_tokens():
    store = OpaqueSessionStore(FakeBackend())
    principal = Principal(user_id="user-1", org_id="org-1")

    with pytest.raises(ValueError, match="access_token"):
        store.create(principal, access_token="")


def test_opaque_session_store_revokes_corrupt_and_explicit_sessions():
    backend = FakeBackend()
    store = OpaqueSessionStore(backend)
    backend.values["orqestra:session:corrupt"] = (60, json.dumps(["not", "a", "record"]))

    assert store.load("corrupt") is None
    assert "orqestra:session:corrupt" not in backend.values

    session_id, _ = store.create(
        Principal(user_id="user-1", org_id="org-1"),
        access_token="server-side-token",
    )
    store.revoke(session_id)

    assert store.load(session_id) is None


def test_opaque_session_store_records_the_issue_time():
    store = OpaqueSessionStore(FakeBackend(), ttl_seconds=120, clock=lambda: 1_234)

    _, record = store.create(
        Principal(user_id="user-1", org_id="org-1"),
        access_token="server-side-token",
    )

    assert record["issued_at_ns"] == 1_234
    assert store.ttl_seconds == 120
