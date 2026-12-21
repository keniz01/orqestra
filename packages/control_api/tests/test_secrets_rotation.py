from __future__ import annotations

import pytest

from control_api.secrets_rotation import rotate_secret
from execution_kernel import Principal


class _Client:
    def __init__(self, *, readback_mismatch: bool = False) -> None:
        self.values: dict[str, str] = {}
        self.readback_mismatch = readback_mismatch
        self.updates = 0

    def update_secret(self, *, SecretId, SecretString):
        self.updates += 1
        self.values[SecretId] = SecretString
        return {"VersionId": "version-1"}

    def get_secret_value(self, *, SecretId):
        value = self.values[SecretId]
        return {"SecretString": "tampered" if self.readback_mismatch else value}


class _Appender:
    def __init__(self) -> None:
        self.events = []

    def append(self, event) -> None:
        self.events.append(event)


def test_rotation_writes_reads_back_and_appends_redacted_evidence():
    client = _Client()
    appender = _Appender()

    result = rotate_secret(
        client,
        appender,
        Principal(user_id="ops-1", org_id="org-1"),
        credential_reference="connectors/org-1/default",
        new_value='{"password":"rotated"}',
    )

    assert client.values["connectors/org-1/default"] == '{"password":"rotated"}'
    assert result.version_id == "version-1"
    assert [event.event_id for event in appender.events] == [result.event_id]
    event = appender.events[0]
    assert event.event_type == "credential.rotated"
    assert event.payload["credential_reference"] == "connectors/org-1/default"
    assert "password" not in str(result)
    assert "password" not in str(event.payload)


def test_rotation_fails_closed_when_read_back_differs():
    appender = _Appender()

    with pytest.raises(RuntimeError, match="read-back"):
        rotate_secret(
            _Client(readback_mismatch=True),
            appender,
            Principal(user_id="ops-1", org_id="org-1"),
            credential_reference="connectors/org-1/default",
            new_value="new-secret",
        )

    assert appender.events == []


def test_rotation_validates_inputs_before_touching_the_secret_manager():
    client = _Client()

    with pytest.raises(ValueError, match="credential_reference"):
        rotate_secret(
            client,
            _Appender(),
            Principal(user_id="ops-1", org_id="org-1"),
            credential_reference=" ",
            new_value="value",
        )
    with pytest.raises(ValueError, match="new_value"):
        rotate_secret(
            client,
            _Appender(),
            Principal(user_id="ops-1", org_id="org-1"),
            credential_reference="connectors/org-1/default",
            new_value=" ",
        )
    with pytest.raises(ValueError, match="maximum size"):
        rotate_secret(
            client,
            _Appender(),
            Principal(user_id="ops-1", org_id="org-1"),
            credential_reference="connectors/org-1/default",
            new_value="x" * 70_000,
        )
    assert client.updates == 0
