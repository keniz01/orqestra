from __future__ import annotations

import pytest
from read_workflows import (
    NarrowingReadWorkflowReplanner,
    ReadPlanStep,
    ReadWorkflowPlan,
    ReadWorkflowResult,
    WorkflowBudget,
    WorkflowResultState,
)


def plan(*source_ids: str, with_discovery: bool = True) -> ReadWorkflowPlan:
    steps = []
    if with_discovery:
        steps.append(
            ReadPlanStep("discover", "catalog.search_semantic_metadata", {"goal": "revenue"})
        )
    if source_ids:
        steps.append(
            ReadPlanStep(
                "read",
                "data.plan_read_query",
                {"goal": "revenue", "source_ids": source_ids},
            )
        )
    return ReadWorkflowPlan(
        goal="revenue",
        steps=tuple(steps),
        budget=WorkflowBudget(max_steps=4, max_evidence=8),
    )


def partial() -> ReadWorkflowResult:
    return ReadWorkflowResult(state=WorkflowResultState.PARTIAL, reason="needs review")


def test_halves_the_read_scope():
    replanned = NarrowingReadWorkflowReplanner().replan(
        "revenue", plan("a", "b", "c", "d"), partial(), 1
    )

    read = replanned.steps[-1]
    assert read.capability == "data.plan_read_query"
    assert read.arguments["source_ids"] == ("a", "b")


def test_drops_a_minimal_read_step_but_keeps_discovery():
    replanned = NarrowingReadWorkflowReplanner().replan(
        "revenue", plan("a"), partial(), 1
    )

    assert [step.step_id for step in replanned.steps] == ["discover"]


def test_never_broadens_capabilities_or_budget():
    previous = plan("a", "b")

    replanned = NarrowingReadWorkflowReplanner().replan(
        "revenue", previous, partial(), 2
    )

    assert {step.capability for step in replanned.steps} <= {
        step.capability for step in previous.steps
    }
    assert replanned.budget == previous.budget
    assert len(replanned.steps) <= len(previous.steps)


def test_returns_the_previous_plan_when_nothing_can_be_narrowed():
    previous = plan("a", with_discovery=False)

    assert (
        NarrowingReadWorkflowReplanner().replan("revenue", previous, partial(), 1)
        == previous
    )


def test_attempt_must_be_positive():
    with pytest.raises(ValueError):
        NarrowingReadWorkflowReplanner().replan("revenue", plan("a"), partial(), 0)
