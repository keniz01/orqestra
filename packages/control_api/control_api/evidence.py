"""Read-back verification of externally retained audit evidence.

The immutable sink stores one JSON object per governance event: the canonical
event payload plus an ``evidence_sha256`` field over that payload. This module
recomputes those hashes and cross-checks each object against the PostgreSQL
ledger so an operator can prove that externally retained evidence matches the
local chain.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

from governance import GovernanceEvent

from .audit import immutable_audit_payload


def canonical_evidence(payload: Mapping[str, Any]) -> bytes:
    """Serialize a payload exactly as the immutable sink does."""

    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")


def evidence_hash(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_evidence(payload)).hexdigest()


def expected_evidence(
    events: Iterable[GovernanceEvent],
) -> dict[str, dict[str, Any]]:
    """Map each ledger event ID to its expected immutable payload."""

    expected: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.event_id in expected:
            raise ValueError("ledger contains duplicate event IDs")
        expected[event.event_id] = immutable_audit_payload(event)
    return expected


def verify_evidence_object(
    key: str,
    body: bytes,
    metadata: Mapping[str, str],
    expected: Mapping[str, Mapping[str, Any]],
) -> tuple[str, ...]:
    """Return mismatch descriptions for one retained evidence object."""

    try:
        stored = json.loads(body)
    except (TypeError, ValueError):
        return (f"{key}: object is not valid JSON",)
    if not isinstance(stored, Mapping):
        return (f"{key}: object is not a JSON object",)
    recorded_hash = stored.get("evidence_sha256")
    payload = {name: value for name, value in stored.items() if name != "evidence_sha256"}
    computed_hash = evidence_hash(payload)
    problems: list[str] = []
    if recorded_hash != computed_hash:
        problems.append(f"{key}: evidence hash does not match its payload")
    if metadata.get("evidence-sha256") != recorded_hash:
        problems.append(f"{key}: object metadata hash does not match")
    event_id = payload.get("event_id")
    expected_payload = expected.get(event_id) if isinstance(event_id, str) else None
    if expected_payload is None:
        problems.append(f"{key}: event is not in the ledger")
    elif dict(expected_payload) != payload:
        problems.append(f"{key}: payload differs from the ledger")
    return tuple(problems)


def verify_evidence_set(
    org_id: str,
    expected: Mapping[str, Mapping[str, Any]],
    objects: Iterable[tuple[str, bytes, Mapping[str, str]]],
) -> tuple[str, ...]:
    """Verify every retained object and require one object per ledger event."""

    problems: list[str] = []
    seen: set[str] = set()
    for key, body, metadata in objects:
        problems.extend(verify_evidence_object(key, body, metadata, expected))
        try:
            stored = json.loads(body)
        except (TypeError, ValueError):
            continue
        if isinstance(stored, Mapping):
            event_id = stored.get("event_id")
            if isinstance(event_id, str):
                seen.add(event_id)
    problems.extend(
        f"{org_id} {event_id}: no retained evidence object"
        for event_id in sorted(set(expected) - seen)
    )
    return tuple(problems)
