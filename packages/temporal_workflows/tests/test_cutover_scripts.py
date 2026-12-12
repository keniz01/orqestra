from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, _REPO_ROOT / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_export_manifest_is_deterministic_and_checks_ownership() -> None:
    from temporal_workflows.export import (
        WorkflowExportValidationError,
        export_legacy_workflow_state,
    )

    tables = {
        "workflow_leases": [
            {"org_id": "org-1", "workflow_id": "wf-1", "lease_id": "l1"}
        ],
        "workflow_idempotency": [],
        "workflow_cancellations": [],
        "workflow_checkpoints": [
            {"org_id": "org-1", "workflow_id": "wf-1", "version": 1}
        ],
    }
    first = export_legacy_workflow_state(tables)
    second = export_legacy_workflow_state(
        {k: list(reversed(v)) for k, v in tables.items()}
    )
    assert first == second
    assert first["manifest"]["tables"]["workflow_leases"]["row_count"] == 1

    tables["workflow_leases"][0]["org_id"] = "  "
    try:
        export_legacy_workflow_state(tables)
    except WorkflowExportValidationError as exc:
        assert "missing tenant ownership" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ownership validation failure")


def test_export_script_jsonable_converts_database_values() -> None:
    script = _load("export_script", "scripts/export-legacy-workflow-state.py")
    converted = script._jsonable(
        {
            "at": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "nested": [{"n": 1}],
        }
    )
    assert converted == {"at": "2026-01-01T00:00:00+00:00", "nested": [{"n": 1}]}


def test_replay_script_selects_latest_checkpoint_per_workflow() -> None:
    script = _load("replay_script", "scripts/replay-temporal-workflows.py")
    artifact = {
        "tables": {
            "workflow_checkpoints": [
                {
                    "org_id": "org-1",
                    "workflow_id": "wf-1",
                    "version": 1,
                    "state_json": {"completed_results": [{"step_id": "old"}]},
                },
                {
                    "org_id": "org-1",
                    "workflow_id": "wf-1",
                    "version": 2,
                    "state_json": {"completed_results": [{"step_id": "new"}]},
                },
                {
                    "org_id": "org-1",
                    "workflow_id": "wf-2",
                    "version": 1,
                    "state_json": {"completed_results": []},
                },
            ]
        }
    }
    workflows = script._workflows_from_export(artifact)
    assert workflows == [
        {"org_id": "org-1", "workflow_id": "wf-1", "completed": [{"step_id": "new"}]}
    ]
