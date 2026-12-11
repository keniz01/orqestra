import copy

import pytest

from workflow_reliability import (
    WorkflowExportValidationError,
    export_legacy_workflow_state,
)


def snapshot():
    return {
        "workflow_leases": [
            {"org_id": "org-1", "workflow_id": "wf-1", "lease_id": "lease-1", "owner_id": "worker", "expires_at": "2030-01-01T00:00:00Z", "version": 1}
        ],
        "workflow_idempotency": [
            {"org_id": "org-1", "key": "key-1", "request_hash": "hash", "response_json": {"ok": True}, "created_at": "2030-01-01T00:00:00Z"}
        ],
        "workflow_cancellations": [
            {"org_id": "org-1", "workflow_id": "wf-2", "reason": "requested", "requested_at": "2030-01-01T00:00:00Z", "version": 1}
        ],
        "workflow_checkpoints": [
            {"org_id": "org-1", "workflow_id": "wf-1", "version": 1, "checkpoint_id": "cp-1", "state_json": {"step": 1}, "created_at": "2030-01-01T00:00:00Z"}
        ],
    }


def test_export_manifest_and_rows_are_deterministic_and_input_is_unchanged():
    original = snapshot()
    shuffled = copy.deepcopy(original)
    shuffled["workflow_leases"].reverse()

    first = export_legacy_workflow_state(original)
    second = export_legacy_workflow_state(shuffled)

    assert first == second
    assert first["manifest"]["sha256"]
    assert first["manifest"]["tables"]["workflow_checkpoints"]["row_count"] == 1
    assert original == snapshot()


def test_export_rejects_missing_tenant_ownership():
    data = snapshot()
    data["workflow_cancellations"][0]["org_id"] = "  "
    with pytest.raises(WorkflowExportValidationError, match="tenant ownership"):
        export_legacy_workflow_state(data)


def test_export_rejects_duplicate_composite_primary_key():
    data = snapshot()
    data["workflow_leases"].append(dict(data["workflow_leases"][0]))
    with pytest.raises(WorkflowExportValidationError, match="duplicate primary key"):
        export_legacy_workflow_state(data)


def test_export_rejects_invalid_checkpoint_reference_key():
    data = snapshot()
    data["workflow_checkpoints"][0]["workflow_id"] = " "
    with pytest.raises(WorkflowExportValidationError, match="workflow_id"):
        export_legacy_workflow_state(data)
