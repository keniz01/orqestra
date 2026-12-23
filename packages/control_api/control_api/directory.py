"""SCIM directory provisioning and session revocation.

SCIM clients authenticate with a tenant-scoped bearer token; the tenant is
resolved from that token and is never read from the request body. Deactivating
a directory user records a per-user revocation timestamp that the session
resolver checks against each session's issue time.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from execution_kernel import DirectoryConflict, DirectoryGroup, DirectoryUser
from governance import GovernanceEvent

from .session_store import SessionBackend
from .settings import load_json_object, read_setting

SCIM_USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
SCIM_GROUP_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Group"
SCIM_LIST_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
SCIM_PATCH_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
SCIM_ERROR_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:Error"
MAX_SCIM_PAGE_SIZE = 100
_SETTING_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
_FILTER = re.compile(r'userName\s+eq\s+"([^"]+)"', re.IGNORECASE)
_UNSUPPORTED_USER_FIELDS = frozenset({"password", "groups"})
_ACTOR = "scim-provisioner"


class DirectoryStore(Protocol):
    """Tenant-scoped directory persistence used by SCIM provisioning."""

    def get_directory_user(self, org_id: str, user_id: str) -> DirectoryUser | None:
        ...

    def list_directory_users(
        self,
        org_id: str,
        *,
        user_name: str | None = None,
        start_index: int = 1,
        count: int = 100,
    ) -> tuple[tuple[DirectoryUser, ...], int]:
        ...

    def upsert_directory_user(
        self,
        org_id: str,
        *,
        user_id: str,
        user_name: str,
        active: bool,
    ) -> DirectoryUser:
        ...

    def get_directory_group(self, org_id: str, group_id: str) -> DirectoryGroup | None:
        ...

    def list_directory_groups(
        self,
        org_id: str,
        *,
        display_name: str | None = None,
        start_index: int = 1,
        count: int = 100,
    ) -> tuple[tuple[DirectoryGroup, ...], int]:
        ...

    def upsert_directory_group(
        self,
        org_id: str,
        *,
        group_id: str,
        display_name: str,
        active: bool,
        member_user_ids: tuple[str, ...] = (),
    ) -> DirectoryGroup:
        ...

class ScimCredentials:
    """Resolve the tenant for a SCIM bearer token from server-owned settings."""

    def __init__(self, tokens: Mapping[str, str]) -> None:
        if not tokens:
            raise ValueError("SCIM credentials must not be empty")
        normalized: dict[str, str] = {}
        seen: set[str] = set()
        for org_id, token in tokens.items():
            if not isinstance(org_id, str) or not org_id.strip():
                raise ValueError("SCIM tenant IDs must be non-empty strings")
            if not isinstance(token, str) or not token.strip():
                raise ValueError("SCIM tokens must be non-empty strings")
            if token in seen:
                raise ValueError("SCIM tokens must be unique per tenant")
            seen.add(token)
            normalized[org_id.strip()] = token.strip()
        self._tokens = normalized

    @classmethod
    def from_environment(cls) -> "ScimCredentials | None":
        raw = read_setting("ORQESTRA_SCIM_CREDENTIALS")
        if not raw:
            return None
        data = load_json_object(raw, label="SCIM credentials")
        tokens: dict[str, str] = {}
        for org_id, setting_name in data.items():
            if not isinstance(setting_name, str) or not _SETTING_NAME.fullmatch(
                setting_name
            ):
                raise ValueError(
                    "SCIM credential values must be uppercase setting names."
                )
            token = read_setting(setting_name)
            if not token:
                raise ValueError(
                    f"{setting_name} is required for SCIM provisioning."
                )
            tokens[org_id] = token
        return cls(tokens)

    def tenant_for(self, authorization: str | None) -> str:
        if not isinstance(authorization, str) or not authorization.startswith(
            "Bearer "
        ):
            raise PermissionError("SCIM bearer token required.")
        presented = authorization[len("Bearer ") :].strip()
        if not presented:
            raise PermissionError("SCIM bearer token required.")
        matched: str | None = None
        candidate = presented.encode("utf-8")
        for org_id, token in self._tokens.items():
            if secrets.compare_digest(candidate, token.encode("utf-8")):
                matched = org_id
        if matched is None:
            raise PermissionError("SCIM bearer token is invalid.")
        return matched


class SessionRevocations:
    """Per-user revocation markers compared with a session's issue time."""

    def __init__(
        self,
        backend: SessionBackend,
        *,
        ttl_seconds: int = 86_400,
        key_prefix: str = "orqestra:revoked:",
        clock: Callable[[], int] = time.time_ns,
    ) -> None:
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be positive")
        if not key_prefix:
            raise ValueError("key_prefix must not be empty")
        self._backend = backend
        self._ttl_seconds = ttl_seconds
        self._key_prefix = key_prefix
        self._clock = clock

    def revoke(self, org_id: str, user_id: str) -> None:
        self._backend.setex(
            self._key(org_id, user_id),
            self._ttl_seconds,
            str(self._clock()),
        )

    def revoked_at(self, org_id: str, user_id: str) -> int:
        raw = self._backend.get(self._key(org_id, user_id))
        if raw is None:
            return 0
        if isinstance(raw, bytes):
            raw = raw.decode("ascii", "strict")
        try:
            return int(raw)
        except (TypeError, ValueError):
            return 2**63 - 1

    def is_revoked(self, org_id: str, user_id: str, issued_at_ns: int) -> bool:
        return issued_at_ns <= self.revoked_at(org_id, user_id)

    def _key(self, org_id: str, user_id: str) -> str:
        return f"{self._key_prefix}{org_id}:{user_id}"


@dataclass(frozen=True, slots=True)
class ScimResult:
    status: int
    payload: dict[str, object] | None = None


class ScimUserService:
    """Minimal SCIM 2.0 User resource boundary over a directory store."""

    def __init__(
        self,
        store: DirectoryStore,
        credentials: ScimCredentials,
        revocations: SessionRevocations,
        *,
        audit_sink: Callable[[GovernanceEvent], None] | None = None,
    ) -> None:
        self._store = store
        self._credentials = credentials
        self._revocations = revocations
        self._audit_sink = audit_sink

    def handle(
        self,
        *,
        authorization: str | None,
        method: str,
        path: str,
        query: Mapping[str, str],
        body: bytes,
    ) -> ScimResult:
        try:
            org_id = self._credentials.tenant_for(authorization)
            return self._dispatch(org_id, method.upper(), path, query, body)
        except PermissionError as exc:
            return ScimResult(401, _error(401, str(exc), "unauthenticated"))
        except _ScimError as exc:
            return ScimResult(
                exc.status, _error(exc.status, exc.detail, exc.scim_type)
            )
        except DirectoryConflict as exc:
            return ScimResult(409, _error(409, str(exc), "uniqueness"))
        except Exception:
            return ScimResult(
                500, _error(500, "Directory provisioning failed.", None)
            )

    def _dispatch(
        self,
        org_id: str,
        method: str,
        path: str,
        query: Mapping[str, str],
        body: bytes,
    ) -> ScimResult:
        if path.rstrip("/") == "/scim/v2/Users":
            if method == "GET":
                return self._list(org_id, query)
            if method == "POST":
                return self._create(org_id, body)
            raise _ScimError(405, "Method not allowed.", None)
        if path.rstrip("/") == "/scim/v2/Groups":
            if method == "GET":
                return self._list_groups(org_id, query)
            if method == "POST":
                return self._create_group(org_id, body)
            raise _ScimError(405, "Method not allowed.", None)
        prefix = "/scim/v2/Users/"
        if path.startswith(prefix) and "/" not in path[len(prefix) :]:
            user_id = path[len(prefix) :]
            if not user_id.strip():
                raise _ScimError(404, "User not found.", None)
            if method == "GET":
                user = self._store.get_directory_user(org_id, user_id)
                if user is None:
                    raise _ScimError(404, "User not found.", None)
                return ScimResult(200, _resource(user))
            if method == "PUT":
                return self._replace(org_id, user_id, body)
            if method == "PATCH":
                return self._patch(org_id, user_id, body)
            if method == "DELETE":
                return self._delete(org_id, user_id)
            raise _ScimError(405, "Method not allowed.", None)
        prefix = "/scim/v2/Groups/"
        if path.startswith(prefix) and "/" not in path[len(prefix) :]:
            group_id = path[len(prefix) :]
            if not group_id.strip():
                raise _ScimError(404, "Group not found.", None)
            if method == "GET":
                group = self._store.get_directory_group(org_id, group_id)
                if group is None:
                    raise _ScimError(404, "Group not found.", None)
                return ScimResult(200, _group_resource(group))
            if method == "PUT":
                return self._replace_group(org_id, group_id, body)
            if method == "PATCH":
                return self._patch_group(org_id, group_id, body)
            if method == "DELETE":
                return self._delete_group(org_id, group_id)
            raise _ScimError(405, "Method not allowed.", None)
        raise _ScimError(404, "Resource not found.", None)

    def _create(self, org_id: str, body: bytes) -> ScimResult:
        payload = _user_payload(body)
        user_id = _required(payload, "externalId")
        user_name = _required(payload, "userName")
        active = payload.get("active", True)
        if not isinstance(active, bool):
            raise _ScimError(400, "active must be a boolean.", "invalidValue")
        existing = self._store.get_directory_user(org_id, user_id)
        user = self._store.upsert_directory_user(
            org_id, user_id=user_id, user_name=user_name, active=active
        )
        self._after_change(
            org_id, user, created=existing is None, reason="SCIM user provisioned."
        )
        return ScimResult(201, _resource(user))

    def _list(self, org_id: str, query: Mapping[str, str]) -> ScimResult:
        start_index = _query_int(query, "startIndex", default=1, minimum=1)
        count = _query_int(
            query, "count", default=MAX_SCIM_PAGE_SIZE, minimum=0,
            maximum=MAX_SCIM_PAGE_SIZE,
        )
        user_name: str | None = None
        raw_filter = query.get("filter")
        if raw_filter:
            match = _FILTER.fullmatch(raw_filter.strip())
            if match is None:
                raise _ScimError(
                    400, "Only userName eq filters are supported.", "invalidFilter"
                )
            user_name = match.group(1)
        users, total = self._store.list_directory_users(
            org_id, user_name=user_name, start_index=start_index, count=count
        )
        return ScimResult(
            200,
            {
                "schemas": [SCIM_LIST_SCHEMA],
                "totalResults": total,
                "startIndex": start_index,
                "itemsPerPage": len(users),
                "Resources": [_resource(user) for user in users],
            },
        )

    def _replace(self, org_id: str, user_id: str, body: bytes) -> ScimResult:
        payload = _user_payload(body)
        external_id = payload.get("externalId")
        if external_id is not None and external_id != user_id:
            raise _ScimError(
                400, "externalId must match the user id.", "invalidValue"
            )
        existing = self._store.get_directory_user(org_id, user_id)
        if existing is None:
            raise _ScimError(404, "User not found.", None)
        user_name = _required(payload, "userName")
        active = payload.get("active", existing.active)
        if not isinstance(active, bool):
            raise _ScimError(400, "active must be a boolean.", "invalidValue")
        user = self._store.upsert_directory_user(
            org_id, user_id=user_id, user_name=user_name, active=active
        )
        self._after_change(org_id, user, created=False, reason="SCIM user replaced.")
        return ScimResult(200, _resource(user))

    def _patch(self, org_id: str, user_id: str, body: bytes) -> ScimResult:
        payload = _json_body(body)
        schemas = payload.get("schemas")
        if not isinstance(schemas, list) or SCIM_PATCH_SCHEMA not in schemas:
            raise _ScimError(400, "PatchOp schema is required.", "invalidSyntax")
        existing = self._store.get_directory_user(org_id, user_id)
        if existing is None:
            raise _ScimError(404, "User not found.", None)
        user_name = existing.user_name
        active = existing.active
        operations = payload.get("Operations")
        if not isinstance(operations, list) or not operations:
            raise _ScimError(400, "Operations must be a non-empty list.", "invalidValue")
        for operation in operations:
            if not isinstance(operation, Mapping):
                raise _ScimError(400, "Operation is invalid.", "invalidValue")
            if str(operation.get("op", "")).lower() != "replace":
                raise _ScimError(400, "Only replace is supported.", "invalidValue")
            path = operation.get("path")
            value = operation.get("value")
            if path in (None, "active"):
                candidate = value
                if path is None:
                    if not isinstance(value, Mapping):
                        raise _ScimError(400, "Value is invalid.", "invalidValue")
                    candidate = value.get("active", active)
                    if "userName" in value:
                        user_name = _text_value(value["userName"], "userName")
                if not isinstance(candidate, bool):
                    raise _ScimError(400, "active must be a boolean.", "invalidValue")
                active = candidate
            elif path == "userName":
                user_name = _text_value(value, "userName")
            else:
                raise _ScimError(400, "Unsupported path.", "invalidPath")
        user = self._store.upsert_directory_user(
            org_id, user_id=user_id, user_name=user_name, active=active
        )
        self._after_change(org_id, user, created=False, reason="SCIM user patched.")
        return ScimResult(200, _resource(user))

    def _delete(self, org_id: str, user_id: str) -> ScimResult:
        existing = self._store.get_directory_user(org_id, user_id)
        if existing is None:
            raise _ScimError(404, "User not found.", None)
        user = self._store.upsert_directory_user(
            org_id,
            user_id=user_id,
            user_name=existing.user_name,
            active=False,
        )
        self._after_change(
            org_id, user, created=False, reason="SCIM user deprovisioned."
        )
        return ScimResult(204)

    def _create_group(self, org_id: str, body: bytes) -> ScimResult:
        payload = _group_payload(body)
        group_id = _required(payload, "externalId")
        display_name = _required(payload, "displayName")
        active = payload.get("active", True)
        if not isinstance(active, bool):
            raise _ScimError(400, "active must be a boolean.", "invalidValue")
        members = _members(payload.get("members", []))
        existing = self._store.get_directory_group(org_id, group_id)
        group = self._store.upsert_directory_group(
            org_id,
            group_id=group_id,
            display_name=display_name,
            active=active,
            member_user_ids=members,
        )
        self._after_group_change(
            org_id, group, created=existing is None, reason="SCIM group provisioned."
        )
        return ScimResult(201, _group_resource(group))

    def _list_groups(self, org_id: str, query: Mapping[str, str]) -> ScimResult:
        start_index = _query_int(query, "startIndex", default=1, minimum=1)
        count = _query_int(
            query, "count", default=MAX_SCIM_PAGE_SIZE, minimum=0,
            maximum=MAX_SCIM_PAGE_SIZE,
        )
        display_name: str | None = None
        raw_filter = query.get("filter")
        if raw_filter:
            match = re.fullmatch(
                r'displayName\s+eq\s+"([^"]+)"', raw_filter.strip(), re.IGNORECASE
            )
            if match is None:
                raise _ScimError(
                    400, "Only displayName eq filters are supported.", "invalidFilter"
                )
            display_name = match.group(1)
        groups, total = self._store.list_directory_groups(
            org_id, display_name=display_name, start_index=start_index, count=count
        )
        return ScimResult(
            200,
            {
                "schemas": [SCIM_LIST_SCHEMA],
                "totalResults": total,
                "startIndex": start_index,
                "itemsPerPage": len(groups),
                "Resources": [_group_resource(group) for group in groups],
            },
        )

    def _replace_group(self, org_id: str, group_id: str, body: bytes) -> ScimResult:
        payload = _group_payload(body)
        external_id = payload.get("externalId")
        if external_id is not None and external_id != group_id:
            raise _ScimError(400, "externalId must match the group id.", "invalidValue")
        existing = self._store.get_directory_group(org_id, group_id)
        if existing is None:
            raise _ScimError(404, "Group not found.", None)
        active = payload.get("active", existing.active)
        if not isinstance(active, bool):
            raise _ScimError(400, "active must be a boolean.", "invalidValue")
        group = self._store.upsert_directory_group(
            org_id,
            group_id=group_id,
            display_name=_required(payload, "displayName"),
            active=active,
            member_user_ids=_members(payload.get("members", [])),
        )
        self._after_group_change(org_id, group, created=False, reason="SCIM group replaced.")
        return ScimResult(200, _group_resource(group))

    def _patch_group(self, org_id: str, group_id: str, body: bytes) -> ScimResult:
        payload = _json_body(body)
        schemas = payload.get("schemas")
        if not isinstance(schemas, list) or SCIM_PATCH_SCHEMA not in schemas:
            raise _ScimError(400, "PatchOp schema is required.", "invalidSyntax")
        existing = self._store.get_directory_group(org_id, group_id)
        if existing is None:
            raise _ScimError(404, "Group not found.", None)
        display_name = existing.display_name
        active = existing.active
        members = existing.member_user_ids
        operations = payload.get("Operations")
        if not isinstance(operations, list) or not operations:
            raise _ScimError(400, "Operations must be a non-empty list.", "invalidValue")
        for operation in operations:
            if not isinstance(operation, Mapping):
                raise _ScimError(400, "Operation is invalid.", "invalidValue")
            if str(operation.get("op", "")).lower() != "replace":
                raise _ScimError(400, "Only replace is supported.", "invalidValue")
            path = operation.get("path")
            value = operation.get("value")
            if path is None:
                if not isinstance(value, Mapping):
                    raise _ScimError(400, "Value is invalid.", "invalidValue")
                if "displayName" in value:
                    display_name = _text_value(value["displayName"], "displayName")
                if "active" in value:
                    candidate = value["active"]
                    if not isinstance(candidate, bool):
                        raise _ScimError(400, "active must be a boolean.", "invalidValue")
                    active = candidate
                if "members" in value:
                    members = _members(value["members"])
            elif path == "displayName":
                display_name = _text_value(value, "displayName")
            elif path == "active":
                if not isinstance(value, bool):
                    raise _ScimError(400, "active must be a boolean.", "invalidValue")
                active = value
            elif path == "members":
                members = _members(value)
            else:
                raise _ScimError(400, "Unsupported path.", "invalidPath")
            if not isinstance(active, bool):
                raise _ScimError(400, "active must be a boolean.", "invalidValue")
        group = self._store.upsert_directory_group(
            org_id,
            group_id=group_id,
            display_name=display_name,
            active=active,
            member_user_ids=members,
        )
        self._after_group_change(org_id, group, created=False, reason="SCIM group patched.")
        return ScimResult(200, _group_resource(group))

    def _delete_group(self, org_id: str, group_id: str) -> ScimResult:
        existing = self._store.get_directory_group(org_id, group_id)
        if existing is None:
            raise _ScimError(404, "Group not found.", None)
        group = self._store.upsert_directory_group(
            org_id,
            group_id=group_id,
            display_name=existing.display_name,
            active=False,
            member_user_ids=existing.member_user_ids,
        )
        self._after_group_change(org_id, group, created=False, reason="SCIM group deprovisioned.")
        return ScimResult(204)

    def _after_change(
        self,
        org_id: str,
        user: DirectoryUser,
        *,
        created: bool,
        reason: str,
    ) -> None:
        if not user.active:
            self._revocations.revoke(org_id, user.user_id)
        if self._audit_sink is None:
            return
        event_type = (
            "scim.user_created"
            if created
            else ("scim.user_updated" if user.active else "scim.user_deactivated")
        )
        self._audit_sink(
            GovernanceEvent(
                org_id=org_id,
                event_type=event_type,
                actor_user_id=_ACTOR,
                decision="allow",
                reason=reason,
                capability="directory.users",
                payload={
                    "user_id": user.user_id,
                    "active": user.active,
                    "version": user.version,
                },
            )
        )

    def _after_group_change(
        self,
        org_id: str,
        group: DirectoryGroup,
        *,
        created: bool,
        reason: str,
    ) -> None:
        if self._audit_sink is None:
            return
        self._audit_sink(
            GovernanceEvent(
                org_id=org_id,
                event_type="scim.group_created" if created else "scim.group_updated",
                actor_user_id=_ACTOR,
                decision="allow",
                reason=reason,
                capability="directory.groups",
                payload={
                    "group_id": group.group_id,
                    "active": group.active,
                    "member_count": len(group.member_user_ids),
                    "version": group.version,
                },
            )
        )


class _ScimError(Exception):
    def __init__(
        self, status: int, detail: str, scim_type: str | None
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.scim_type = scim_type


def _json_body(body: bytes) -> Mapping[str, Any]:
    try:
        payload = json.loads(body or b"{}")
    except (TypeError, ValueError) as exc:
        raise _ScimError(400, "Request body is not valid JSON.", "invalidSyntax") from exc
    if not isinstance(payload, Mapping):
        raise _ScimError(400, "Request body must be an object.", "invalidSyntax")
    return payload


def _user_payload(body: bytes) -> Mapping[str, Any]:
    payload = _json_body(body)
    schemas = payload.get("schemas")
    if not isinstance(schemas, list) or SCIM_USER_SCHEMA not in schemas:
        raise _ScimError(400, "User schema is required.", "invalidSyntax")
    for field_name in _UNSUPPORTED_USER_FIELDS:
        if field_name in payload:
            raise _ScimError(
                400, f"{field_name} is not supported.", "invalidValue"
            )
    return payload


def _group_payload(body: bytes) -> Mapping[str, Any]:
    payload = _json_body(body)
    schemas = payload.get("schemas")
    if not isinstance(schemas, list) or SCIM_GROUP_SCHEMA not in schemas:
        raise _ScimError(400, "Group schema is required.", "invalidSyntax")
    return payload


def _members(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise _ScimError(400, "members must be a list.", "invalidValue")
    result: list[str] = []
    for member in value:
        if not isinstance(member, Mapping):
            raise _ScimError(400, "Group member is invalid.", "invalidValue")
        user_id = _text_value(member.get("value", member.get("id")), "member")
        if user_id in result:
            raise _ScimError(400, "Group members must be unique.", "invalidValue")
        result.append(user_id)
    return tuple(result)


def _required(payload: Mapping[str, Any], field_name: str) -> str:
    return _text_value(payload.get(field_name), field_name)


def _text_value(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _ScimError(
            400, f"{field_name} must be a non-empty string.", "invalidValue"
        )
    return value.strip()


def _query_int(
    query: Mapping[str, str],
    name: str,
    *,
    default: int,
    minimum: int,
    maximum: int | None = None,
) -> int:
    raw = query.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise _ScimError(400, f"{name} must be an integer.", "invalidValue") from exc
    if value < minimum or (maximum is not None and value > maximum):
        raise _ScimError(400, f"{name} is out of range.", "invalidValue")
    return value


def _resource(user: DirectoryUser) -> dict[str, object]:
    return {
        "schemas": [SCIM_USER_SCHEMA],
        "id": user.user_id,
        "externalId": user.user_id,
        "userName": user.user_name,
        "active": user.active,
        "meta": {
            "resourceType": "User",
            "created": _isoformat(user.created_at),
            "lastModified": _isoformat(user.updated_at),
            "version": f'W/"{user.version}"',
        },
    }


def _group_resource(group: DirectoryGroup) -> dict[str, object]:
    return {
        "schemas": [SCIM_GROUP_SCHEMA],
        "id": group.group_id,
        "externalId": group.group_id,
        "displayName": group.display_name,
        "active": group.active,
        "members": [{"value": user_id, "$ref": f"/scim/v2/Users/{user_id}"} for user_id in group.member_user_ids],
        "meta": {
            "resourceType": "Group",
            "created": _isoformat(group.created_at),
            "lastModified": _isoformat(group.updated_at),
            "version": f'W/"{group.version}"',
        },
    }


def _isoformat(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _error(status: int, detail: str, scim_type: str | None) -> dict[str, object]:
    payload: dict[str, object] = {
        "schemas": [SCIM_ERROR_SCHEMA],
        "status": str(status),
        "detail": detail,
    }
    if scim_type is not None:
        payload["scimType"] = scim_type
    return payload
