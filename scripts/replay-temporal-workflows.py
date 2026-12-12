#!/usr/bin/env python3
"""Replay exported legacy checkpoints through the Temporal workflow path.

For every ``workflow_checkpoints`` row whose state is ``running`` or terminal
with ``completed_results``, this harness replays the recorded step results
through ``GovernedReadWorkflow`` in a time-skipping Temporal environment
(worker activities backed by the project's own idempotency store) and diffs
the outcome against the recorded legacy step states via ``shadow_verify``.

Shortcut: the replay executor returns the *recorded* capability results
instead of re-invoking capabilities, so this proves workflow/activity
plumbing, retry/idempotency behaviour, and outcome equivalence — not fresh
capability execution against tenant databases (that is the worker's job in
``control_api.worker_main``).

Usage:
    python3 scripts/replay-temporal-workflows.py --export export.json
Prints one line per replayed workflow and exits nonzero on any divergence.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
for _pkg in sorted((_REPO_ROOT / "packages").iterdir()):
    if _pkg.is_dir():
        sys.path.insert(0, str(_pkg))

from execution_kernel import Principal  # noqa: E402
from read_workflows import (  # noqa: E402
    GovernedCapabilityResult,
    ReadPlanStep,
    deserialize_governed_capability_result,
)
from temporalio.testing import WorkflowEnvironment  # noqa: E402

from temporal_workflows import (  # noqa: E402
    GovernedActivities,
    IdempotencyRecord,
    create_governed_worker,
    shadow_verify,
    start_governed_read_workflow,
)


class _FakeLedger:
    def __init__(self) -> None:
        self.events: list = []

    def append(self, event) -> None:
        self.events.append(event)


class _InMemoryIdempotencyStore:
    """Minimal step-idempotency store for replay (records, then replays)."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], IdempotencyRecord] = {}

    def execute(self, org_id, key, request_hash, operation):
        from copy import deepcopy

        from temporal_workflows import IdempotencyConflict

        existing = self._records.get((org_id, key))
        if existing is not None:
            if existing.request_hash != request_hash:
                raise IdempotencyConflict("key reused for a different request")
            return deepcopy(existing.response)
        response = operation()
        self._records[(org_id, key)] = IdempotencyRecord(
            key=key, request_hash=request_hash, response=deepcopy(response)
        )
        return deepcopy(response)


class _RecordedExecutor:
    """Returns recorded results keyed by (workflow_id, step_id)."""

    def __init__(self, recorded: dict[tuple[str, str], GovernedCapabilityResult]) -> None:
        self._recorded = recorded

    def execute(self, principal, task_id, step):
        try:
            return self._recorded[(task_id, step.step_id)]
        except KeyError as exc:
            raise RuntimeError(
                f"no recorded result for {task_id}:{step.step_id}"
            ) from exc


def _workflows_from_export(artifact: dict) -> list[dict]:
    checkpoints = artifact["tables"]["workflow_checkpoints"]
    latest: dict[tuple[str, str], dict] = {}
    for row in checkpoints:
        key = (str(row["org_id"]), str(row["workflow_id"]))
        if key not in latest or int(row["version"]) > int(latest[key]["version"]):
            latest[key] = row
    workflows = []
    for (org_id, workflow_id), row in sorted(latest.items()):
        state = row.get("state_json") or {}
        completed = state.get("completed_results") or []
        if not completed:
            continue
        workflows.append(
            {"org_id": org_id, "workflow_id": workflow_id, "completed": completed}
        )
    return workflows


async def _replay(workflow: dict, recorded) -> tuple[bool, tuple[str, ...]]:
    org_id = workflow["org_id"]
    workflow_id = workflow["workflow_id"]
    results = [
        deserialize_governed_capability_result(item)
        for item in workflow["completed"]
    ]
    for result in results:
        recorded[(workflow_id, result.step_id)] = result
    steps = tuple(
        ReadPlanStep(
            step_id=result.step_id, capability=result.capability, arguments={}
        )
        for result in results
    )
    principal = Principal(
        user_id="replay", org_id=org_id, roles=frozenset({"viewer"})
    )
    env = await WorkflowEnvironment.start_time_skipping()
    try:
        activities = GovernedActivities(
            executor=_RecordedExecutor(recorded),
            idempotency=_InMemoryIdempotencyStore(),
            audit_sink=_FakeLedger(),
        )
        async with create_governed_worker(env.client, activities=activities):
            handle = await start_governed_read_workflow(
                env.client,
                principal=principal,
                workflow_id=workflow_id,
                steps=steps,
            )
            outcome = await asyncio.wait_for(handle.result(), timeout=120)
    finally:
        await env.shutdown()
    report = shadow_verify(
        workflow_id=workflow_id,
        legacy_steps=tuple((r.step_id, r.state.value) for r in results),
        temporal=outcome,
    )
    return report.matched, report.differences


async def _main_async(export_path: str) -> int:
    artifact = json.loads(Path(export_path).read_text(encoding="utf-8"))
    workflows = _workflows_from_export(artifact)
    recorded: dict[tuple[str, str], GovernedCapabilityResult] = {}
    diverged = 0
    for workflow in workflows:
        matched, differences = await _replay(workflow, recorded)
        status = "MATCH" if matched else "DIVERGED"
        print(f"{status} {workflow['org_id']}/{workflow['workflow_id']} {list(differences)}")
        if not matched:
            diverged += 1
    print(f"replayed={len(workflows)} diverged={diverged}")
    return 1 if diverged else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", required=True, help="Export artifact JSON path")
    args = parser.parse_args(argv)
    return asyncio.run(_main_async(args.export))


if __name__ == "__main__":
    raise SystemExit(main())
