from __future__ import annotations

import json
from datetime import datetime, timezone

from control_api.directory import (
    SCIM_GROUP_SCHEMA,
    SCIM_PATCH_SCHEMA,
    SCIM_USER_SCHEMA,
    ScimCredentials,
    ScimUserService,
    SessionRevocations,
)
from execution_kernel import DirectoryConflict, DirectoryGroup, DirectoryUser

_AUTHORIZATION = "Bearer token-1"


class _Store:
    def __init__(self) -> None:
        self.users: dict[tuple[str, str], DirectoryUser] = {}
        self.groups: dict[tuple[str, str], DirectoryGroup] = {}

    def get_directory_user(self, org_id: str, user_id: str) -> DirectoryUser | None:
        return self.users.get((org_id, user_id))

    def list_directory_users(
        self, org_id, *, user_name=None, start_index=1, count=100
    ):
        users = sorted(
            (
                user
                for (owner, _), user in self.users.items()
                if owner == org_id and (user_name is None or user.user_name == user_name)
            ),
            key=lambda user: (user.user_name, user.user_id),
        )
        return tuple(users[start_index - 1 : start_index - 1 + count]), len(users)

    def upsert_directory_user(self, org_id, *, user_id, user_name, active):
        if any(
            owner == org_id and user.user_name == user_name and key != user_id
            for (owner, key), user in self.users.items()
        ):
            raise DirectoryConflict("Directory user name is already in use.")
        existing = self.users.get((org_id, user_id))
        now = datetime.now(timezone.utc)
        user = DirectoryUser(
            org_id=org_id,
            user_id=user_id,
            user_name=user_name,
            active=active,
            version=existing.version + 1 if existing else 1,
            created_at=existing.created_at if existing else now,
            updated_at=now,
        )
        self.users[(org_id, user_id)] = user
        return user

    def get_directory_group(self, org_id, group_id):
        return self.groups.get((org_id, group_id))

    def list_directory_groups(
        self, org_id, *, display_name=None, start_index=1, count=100
    ):
        groups = sorted(
            (
                group
                for (owner, _), group in self.groups.items()
                if owner == org_id
                and (display_name is None or group.display_name == display_name)
            ),
            key=lambda group: (group.display_name, group.group_id),
        )
        return tuple(groups[start_index - 1 : start_index - 1 + count]), len(groups)

    def upsert_directory_group(
        self, org_id, *, group_id, display_name, active, member_user_ids=()
    ):
        if any(
            owner == org_id
            and group.display_name == display_name
            and key != group_id
            for (owner, key), group in self.groups.items()
        ):
            raise DirectoryConflict("Directory group display name is already in use.")
        if any((org_id, member_id) not in self.users for member_id in member_user_ids):
            raise DirectoryConflict("Directory group contains an unknown user.")
        existing = self.groups.get((org_id, group_id))
        now = datetime.now(timezone.utc)
        group = DirectoryGroup(
            org_id=org_id,
            group_id=group_id,
            display_name=display_name,
            active=active,
            version=existing.version + 1 if existing else 1,
            created_at=existing.created_at if existing else now,
            updated_at=now,
            member_user_ids=tuple(member_user_ids),
        )
        self.groups[(org_id, group_id)] = group
        return group


class _Backend:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def setex(self, key, ttl_seconds, value):
        self.values[key] = value

    def get(self, key):
        return self.values.get(key)

    def getdel(self, key):
        return self.values.pop(key, None)

    def delete(self, key):
        self.values.pop(key, None)

    def check_ready(self):
        return True


class _Clock:
    def __init__(self, value: int) -> None:
        self.value = value

    def __call__(self) -> int:
        return self.value


def _service():
    store = _Store()
    backend = _Backend()
    clock = _Clock(1_000)
    revocations = SessionRevocations(backend, clock=clock)
    audit = []
    service = ScimUserService(
        store,
        ScimCredentials({"org-1": "token-1", "org-2": "token-2"}),
        revocations,
        audit_sink=audit.append,
    )
    return service, store, backend, clock, audit


def _user_body(user_id="user-1", user_name="ada", active=True) -> bytes:
    return json.dumps(
        {
            "schemas": [SCIM_USER_SCHEMA],
            "externalId": user_id,
            "userName": user_name,
            "active": active,
        }
    ).encode()


def _call(service, *, method="GET", path="/scim/v2/Users", query=None, body=b"", authorization=_AUTHORIZATION):
    return service.handle(
        authorization=authorization,
        method=method,
        path=path,
        query=query or {},
        body=body,
    )


def test_scim_create_provisions_a_user_and_audits_it():
    service, store, _, _, audit = _service()

    result = _call(service, method="POST", body=_user_body())

    assert result.status == 201
    assert result.payload["externalId"] == "user-1"
    assert result.payload["userName"] == "ada"
    assert result.payload["active"] is True
    assert store.get_directory_user("org-1", "user-1").user_name == "ada"
    assert [event.event_type for event in audit] == ["scim.user_created"]
    assert audit[0].org_id == "org-1"


def test_scim_rejects_missing_or_invalid_bearer_tokens():
    service, store, _, _, _ = _service()

    for authorization in (None, "Basic abc", "Bearer wrong"):
        result = _call(
            service, method="POST", body=_user_body(), authorization=authorization
        )
        assert result.status == 401
    assert store.users == {}


def test_scim_tenant_is_derived_from_the_token_not_the_request():
    service, _, _, _, _ = _service()
    _call(service, method="POST", body=_user_body())

    denied = _call(service, path="/scim/v2/Users/user-1", authorization="Bearer token-2")
    allowed = _call(service, path="/scim/v2/Users/user-1")

    assert denied.status == 404
    assert allowed.status == 200


def test_scim_deactivation_revokes_older_sessions_only():
    service, _, backend, clock, audit = _service()
    _call(service, method="POST", body=_user_body())
    revocations = SessionRevocations(backend, clock=clock)

    clock.value = 2_000
    result = _call(
        service,
        method="PATCH",
        path="/scim/v2/Users/user-1",
        body=json.dumps(
            {
                "schemas": [SCIM_PATCH_SCHEMA],
                "Operations": [{"op": "replace", "path": "active", "value": False}],
            }
        ).encode(),
    )

    assert result.status == 200
    assert result.payload["active"] is False
    assert revocations.is_revoked("org-1", "user-1", 1_500) is True
    assert revocations.is_revoked("org-1", "user-1", 2_000) is True
    assert revocations.is_revoked("org-1", "user-1", 2_001) is False
    assert revocations.is_revoked("org-2", "user-1", 1_500) is False
    assert audit[-1].event_type == "scim.user_deactivated"


def test_scim_delete_deactivates_instead_of_removing_the_record():
    service, store, _, _, _ = _service()
    _call(service, method="POST", body=_user_body())

    result = _call(service, method="DELETE", path="/scim/v2/Users/user-1")

    assert result.status == 204
    assert result.payload is None
    assert store.get_directory_user("org-1", "user-1").active is False


def test_scim_rejects_unsupported_and_conflicting_resources():
    service, _, _, _, _ = _service()
    password_body = json.dumps(
        {
            "schemas": [SCIM_USER_SCHEMA],
            "externalId": "user-1",
            "userName": "ada",
            "password": "secret",
        }
    ).encode()

    assert _call(service, method="POST", body=password_body).status == 400

    _call(service, method="POST", body=_user_body())
    conflict = _call(
        service,
        method="POST",
        body=_user_body(user_id="user-2", user_name="ada"),
    )
    assert conflict.status == 409


def test_scim_replace_rejects_a_mismatched_external_id():
    service, _, _, _, _ = _service()
    _call(service, method="POST", body=_user_body())

    result = _call(
        service,
        method="PUT",
        path="/scim/v2/Users/user-1",
        body=_user_body(user_id="user-2"),
    )

    assert result.status == 400


def test_scim_list_supports_pagination_and_a_username_filter():
    service, _, _, _, _ = _service()
    for index in range(3):
        _call(
            service,
            method="POST",
            body=_user_body(user_id=f"user-{index}", user_name=f"name-{index}"),
        )

    page = _call(service, query={"startIndex": "2", "count": "1"})
    filtered = _call(service, query={"filter": 'userName eq "name-2"'})

    assert page.payload["totalResults"] == 3
    assert page.payload["startIndex"] == 2
    assert page.payload["itemsPerPage"] == 1
    assert page.payload["Resources"][0]["userName"] == "name-1"
    assert filtered.payload["totalResults"] == 1
    assert filtered.payload["Resources"][0]["userName"] == "name-2"


def test_scim_rejects_unsupported_filters_and_query_values():
    service, _, _, _, _ = _service()

    assert _call(service, query={"filter": "active eq true"}).status == 400
    assert _call(service, query={"count": "1000"}).status == 400
    assert _call(service, query={"startIndex": "0"}).status == 400


def _group_body(group_id="group-1", display_name="Analysts", members=()):
    return json.dumps(
        {
            "schemas": [SCIM_GROUP_SCHEMA],
            "externalId": group_id,
            "displayName": display_name,
            "members": [{"value": member} for member in members],
        }
    ).encode()


def test_scim_groups_provision_members_and_keep_tenants_isolated():
    service, store, _, _, _ = _service()
    _call(service, method="POST", body=_user_body())
    created = _call(
        service,
        method="POST",
        path="/scim/v2/Groups",
        body=_group_body(members=("user-1",)),
    )

    assert created.status == 201
    assert created.payload["members"][0]["value"] == "user-1"
    assert store.groups[("org-1", "group-1")].member_user_ids == ("user-1",)
    assert _call(service, path="/scim/v2/Groups/group-1", authorization="Bearer token-2").status == 404


def test_scim_groups_reject_unknown_or_conflicting_members_and_names():
    service, _, _, _, _ = _service()
    unknown = _call(
        service,
        method="POST",
        path="/scim/v2/Groups",
        body=_group_body(members=("missing",)),
    )
    assert unknown.status == 409

    _call(service, method="POST", body=_user_body())
    _call(
        service,
        method="POST",
        path="/scim/v2/Groups",
        body=_group_body(members=("user-1",)),
    )
    conflict = _call(
        service,
        method="POST",
        path="/scim/v2/Groups",
        body=_group_body(group_id="group-2", members=("user-1",)),
    )
    assert conflict.status == 409
