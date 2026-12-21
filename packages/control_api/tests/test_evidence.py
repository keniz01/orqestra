from __future__ import annotations

import json

from control_api.evidence import (
    evidence_hash,
    expected_evidence,
    verify_evidence_set,
)
from governance import GovernanceEvent


def _event(event_id: str = "event-1") -> GovernanceEvent:
    return GovernanceEvent(
        org_id="org-1",
        event_type="workflow.started",
        actor_user_id="user-1",
        decision="allow",
        reason="test event",
        event_id=event_id,
    )


def _object(payload):
    stored = dict(payload)
    stored["evidence_sha256"] = evidence_hash(payload)
    body = json.dumps(
        stored, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return body, {"evidence-sha256": stored["evidence_sha256"]}


def test_a_clean_evidence_set_verifies():
    event = _event()
    expected = expected_evidence([event])
    body, metadata = _object(expected[event.event_id])

    problems = verify_evidence_set(
        "org-1", expected, [("orqestra-audit/org-1/event-1.json", body, metadata)]
    )

    assert problems == ()


def test_tampered_payloads_are_reported():
    event = _event()
    expected = expected_evidence([event])
    body, metadata = _object(expected[event.event_id])
    stored = json.loads(body)
    stored["decision"] = "deny"
    tampered = json.dumps(stored, separators=(",", ":")).encode("utf-8")

    problems = verify_evidence_set(
        "org-1", expected, [("key", tampered, metadata)]
    )

    assert any("evidence hash" in problem for problem in problems)
    assert any("differs from the ledger" in problem for problem in problems)


def test_metadata_hash_mismatch_is_reported():
    event = _event()
    expected = expected_evidence([event])
    body, _ = _object(expected[event.event_id])

    problems = verify_evidence_set(
        "org-1", expected, [("key", body, {"evidence-sha256": "wrong"})]
    )

    assert any("metadata" in problem for problem in problems)


def test_missing_and_extra_objects_are_reported():
    first = _event("event-1")
    second = _event("event-2")
    expected = expected_evidence([first, second])
    body, metadata = _object(expected[first.event_id])
    extra = _event("event-3")
    extra_body, extra_metadata = _object(expected_evidence([extra])[extra.event_id])

    problems = verify_evidence_set(
        "org-1",
        expected,
        [("first", body, metadata), ("extra", extra_body, extra_metadata)],
    )

    assert any("event-2: no retained evidence object" in problem for problem in problems)
    assert any("event is not in the ledger" in problem for problem in problems)


def test_invalid_objects_are_reported():
    expected = expected_evidence([_event()])

    problems = verify_evidence_set(
        "org-1", expected, [("key", b"not json", {})]
    )

    assert problems == (
        "key: object is not valid JSON",
        "org-1 event-1: no retained evidence object",
    )
