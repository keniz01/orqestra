from __future__ import annotations

import asyncio
import threading

import pytest
from execution_kernel import Principal
from read_workflows import (
    CapabilityResultState,
    GovernedCapabilityResult,
    ReadPlanStep,
)
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ActivityError, ApplicationError, CancelledError
from temporalio.testing import WorkflowEnvironment

from temporal_workflows import (
    GovernedActivities,
    IdempotencyConflict,
    IdempotencyRecord,
    ScheduledGovernedReadWorkflow,
    ScheduledReadRequest,
    create_governed_worker,
    start_governed_read_workflow,
)


class _FakeIdempotencyStore:
    """Test fake implementing the StepIdempotencyStore protocol."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], IdempotencyRecord] = {}

    def get(self, org_id: str, key: str) -> IdempotencyRecord | None:
        from copy import deepcopy

        record = self._records.get((org_id, key))
        return deepcopy(record) if record is not None else None

    def execute(self, org_id, key, request_hash, operation):
        from copy import deepcopy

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

RESULT_TIMEOUT = 60

# Explicit test fixture (Wave 3-C): recording governance-event sink.
# Ledger authority is covered by live PostgreSQL tests in governance/.
class _FakeLedger:
    def __init__(self) -> None:
        self._events: list = []

    def append(self, event) -> None:
        self._events.append(event)

    def events_for(self, principal, *, task_id=None):
        return tuple(
            e for e in self._events
            if e.org_id == principal.org_id and (task_id is None or e.task_id == task_id)
        )



class FakeExecutor:
    def __init__(self, *, failures_before_success: int = 0, block: threading.Event | None = None):
        self.calls: list[tuple[Principal, str, ReadPlanStep]] = []
        self.failures_before_success = failures_before_success
        self.block = block
        self.entered = threading.Event()

    def execute(self, principal, task_id, step):
        self.entered.set()
        if self.block is not None:
            self.block.wait(timeout=30)
        self.calls.append((principal, task_id, step))
        if self.failures_before_success > 0:
            self.failures_before_success -= 1
            raise RuntimeError("transient executor failure")
        return GovernedCapabilityResult(
            step_id=step.step_id,
            capability=step.capability,
            state=CapabilityResultState.SUCCEEDED,
            query_hash=f"hash-{step.step_id}",
        )


class CrashAfterRecordStore(_FakeIdempotencyStore):
    """Records the operation, then loses the response once (simulated crash)."""

    def __init__(self) -> None:
        super().__init__()
        self.crashes_left = 1

    def execute(self, org_id, key, request_hash, operation):
        result = super().execute(org_id, key, request_hash, operation)
        if self.crashes_left:
            self.crashes_left -= 1
            raise RuntimeError("simulated lost activity response")
        return result


def steps(*step_ids: str) -> tuple[ReadPlanStep, ...]:
    return tuple(
        ReadPlanStep(step_id=step_id, capability="analytics.read", arguments={})
        for step_id in step_ids
    )


def principal() -> Principal:
    return Principal(user_id="user-1", org_id="org-1", roles=frozenset({"viewer"}))


async def run_workflow(
    *,
    executor: FakeExecutor,
    idempotency: _FakeIdempotencyStore,
    ledger: _FakeLedger,
    step_ids: tuple[str, ...] = ("s1", "s2"),
):
    env = await WorkflowEnvironment.start_time_skipping()
    try:
        activities = GovernedActivities(
            executor=executor, idempotency=idempotency, audit_sink=ledger
        )
        async with create_governed_worker(env.client, activities=activities):
            handle = await start_governed_read_workflow(
                env.client,
                principal=principal(),
                workflow_id="task-1",
                steps=steps(*step_ids),
            )
            assert handle.id == "orqestra:org-1:task-1"
            return await asyncio.wait_for(handle.result(), timeout=RESULT_TIMEOUT)
    finally:
        await env.shutdown()


def terminal_events(ledger: _FakeLedger):
    return [
        event
        for event in ledger.events_for(principal())
        if event.event_type.startswith("workflow.temporal.")
    ]


def test_workflow_executes_steps_in_order_and_records_completion():
    executor = FakeExecutor()
    ledger = _FakeLedger()

    outcome = asyncio.run(
        run_workflow(
            executor=executor,
            idempotency=_FakeIdempotencyStore(),
            ledger=ledger,
        )
    )

    assert [call[2].step_id for call in executor.calls] == ["s1", "s2"]
    assert all(call[0].org_id == "org-1" for call in executor.calls)
    assert all(call[0].roles == frozenset({"viewer"}) for call in executor.calls)
    assert all(call[1] == "task-1" for call in executor.calls)
    assert outcome.terminal_status == "completed"
    assert [(step.step_id, step.state) for step in outcome.steps] == [
        ("s1", "succeeded"),
        ("s2", "succeeded"),
    ]
    events = terminal_events(ledger)
    assert [event.event_type for event in events] == ["workflow.temporal.completed"]
    assert events[0].payload["steps_completed"] == 2


def test_activity_retry_after_lost_response_does_not_repeat_side_effect():
    executor = FakeExecutor()
    ledger = _FakeLedger()

    outcome = asyncio.run(
        run_workflow(
            executor=executor,
            idempotency=CrashAfterRecordStore(),
            ledger=ledger,
            step_ids=("s1",),
        )
    )

    assert outcome.terminal_status == "completed"
    assert len(executor.calls) == 1


def test_transient_activity_failure_retries_within_bound():
    executor = FakeExecutor(failures_before_success=1)
    ledger = _FakeLedger()

    outcome = asyncio.run(
        run_workflow(
            executor=executor,
            idempotency=_FakeIdempotencyStore(),
            ledger=ledger,
            step_ids=("s1",),
        )
    )

    assert outcome.terminal_status == "completed"
    assert len(executor.calls) == 2
    assert [event.event_type for event in terminal_events(ledger)] == [
        "workflow.temporal.completed"
    ]


def test_exhausted_retries_record_failed_terminal_state():
    executor = FakeExecutor(failures_before_success=99)
    ledger = _FakeLedger()

    async def scenario():
        env = await WorkflowEnvironment.start_time_skipping()
        try:
            activities = GovernedActivities(
                executor=executor,
                idempotency=_FakeIdempotencyStore(),
                audit_sink=ledger,
            )
            async with create_governed_worker(env.client, activities=activities):
                handle = await start_governed_read_workflow(
                    env.client,
                    principal=principal(),
                    workflow_id="task-1",
                    steps=steps("s1"),
                )
                with pytest.raises(WorkflowFailureError) as raised:
                    await asyncio.wait_for(
                        handle.result(), timeout=RESULT_TIMEOUT
                    )
                assert isinstance(raised.value.cause, ActivityError)
                assert isinstance(raised.value.cause.cause, ApplicationError)
        finally:
            await env.shutdown()

    asyncio.run(scenario())

    assert len(executor.calls) == 3
    events = terminal_events(ledger)
    assert [event.event_type for event in events] == ["workflow.temporal.failed"]
    assert events[0].decision == "deny"
    assert events[0].payload["steps_completed"] == 0


def test_cancellation_records_terminal_state_and_propagates():
    release = threading.Event()
    executor = FakeExecutor(block=release)
    ledger = _FakeLedger()

    async def scenario():
        env = await WorkflowEnvironment.start_time_skipping()
        try:
            activities = GovernedActivities(
                executor=executor,
                idempotency=_FakeIdempotencyStore(),
                audit_sink=ledger,
            )
            async with create_governed_worker(env.client, activities=activities):
                handle = await start_governed_read_workflow(
                    env.client,
                    principal=principal(),
                    workflow_id="task-1",
                    steps=steps("s1"),
                )
                assert await asyncio.to_thread(executor.entered.wait, 10)
                await handle.cancel()
                with pytest.raises(WorkflowFailureError) as raised:
                    await asyncio.wait_for(
                        handle.result(), timeout=RESULT_TIMEOUT
                    )
                assert isinstance(raised.value.cause, CancelledError)
        finally:
            release.set()
            await env.shutdown()

    asyncio.run(scenario())

    events = terminal_events(ledger)
    assert [event.event_type for event in events] == ["workflow.temporal.cancelled"]
    assert events[0].payload["steps_completed"] == 0


def test_scheduled_runs_get_distinct_execution_identities():
    async def run():
        env = await WorkflowEnvironment.start_time_skipping()
        try:
            executor = FakeExecutor()
            activities = GovernedActivities(
                executor=executor,
                idempotency=_FakeIdempotencyStore(),
                audit_sink=_FakeLedger(),
            )
            async with create_governed_worker(env.client, activities=activities):
                request = ScheduledReadRequest(
                    org_id="org-1",
                    user_id="user-1",
                    roles=("viewer",),
                    schedule_id="abc123",
                    steps=steps("s1"),
                )
                outcomes = [
                    await env.client.execute_workflow(
                        ScheduledGovernedReadWorkflow.run,
                        request,
                        id=f"scheduled-{index}",
                        task_queue="orqestra-governed-read",
                    )
                    for index in range(2)
                ]
                return outcomes, list(executor.calls)
        finally:
            await env.shutdown()

    outcomes, calls = asyncio.run(run())

    assert outcomes[0].workflow_id != outcomes[1].workflow_id
    assert calls[0][1] != calls[1][1]
    assert all(call[1].startswith("abc123-") for call in calls)
