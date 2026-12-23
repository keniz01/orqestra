"""Trajectory evaluation gate for the bounded governed read loop.

Each case scripts capability results per attempt and asserts the assembled
outcome, the critique, and the hard invariants of the loop: capabilities,
budgets, and read scope may narrow but never broaden.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from read_workflows import (
    CapabilityResultState,
    CritiqueState,
    Evidence,
    EvidenceCritic,
    GovernedCapabilityResult,
    NarrowingReadWorkflowReplanner,
    ReadPlanStep,
    ReadWorkflowPlan,
    ResultAssemblingReadWorkflowRunner,
    WorkflowBudget,
    WorkflowResultState,
)

CASES_ROOT = Path(__file__).parent / "cases" / "trajectory"
CASES = sorted(CASES_ROOT.rglob("*.json"))


def _plan(raw: dict) -> ReadWorkflowPlan:
    budget = raw.get("budget", {})
    return ReadWorkflowPlan(
        goal=raw["goal"],
        steps=tuple(
            ReadPlanStep(
                step["step_id"],
                step["capability"],
                step.get("arguments", {}),
            )
            for step in raw["steps"]
        ),
        budget=WorkflowBudget(
            max_steps=budget.get("max_steps", 8),
            max_evidence=budget.get("max_evidence", 128),
        ),
    )


def _result(raw: dict) -> GovernedCapabilityResult:
    return GovernedCapabilityResult(
        step_id=raw["step_id"],
        capability=raw["capability"],
        state=CapabilityResultState(raw["state"]),
        value=raw.get("value"),
        confidence=raw.get("confidence"),
        query_hash=raw.get("query_hash"),
        evidence=tuple(
            Evidence(
                source=item["source"],
                reference=item["reference"],
                capability=item["capability"],
                query_hash=item.get("query_hash"),
                metadata=item.get("metadata", {}),
            )
            for item in raw.get("evidence", [])
        ),
    )


def _source_ids(plan: ReadWorkflowPlan) -> dict[str, tuple[str, ...]]:
    return {
        step.step_id: tuple(step.arguments.get("source_ids", ()))
        for step in plan.steps
    }


@pytest.mark.parametrize(
    "case_path", CASES, ids=[str(p.relative_to(CASES_ROOT)) for p in CASES]
)
def test_trajectory_case(case_path: Path) -> None:
    case = json.loads(case_path.read_text())
    plan = _plan(case["plan"] | {"goal": case["goal"]})
    original_capabilities = {step.capability for step in plan.steps}
    original_budget = plan.budget
    original_sources = _source_ids(plan)
    original_provenance = plan.provenance
    runner = ResultAssemblingReadWorkflowRunner()
    critic = EvidenceCritic()
    replanner = NarrowingReadWorkflowReplanner()
    max_replans = case.get("max_replans", 1)
    attempts = 0
    result = None
    critique = None

    for attempt in range(max_replans + 1):
        scripted = case["attempts"][min(attempt, len(case["attempts"]) - 1)]
        result = runner.run(plan, [_result(raw) for raw in scripted["results"]])
        critique = critic.critique(plan, result)
        result = replace(result, critique=critique)
        attempts += 1

        assert {step.capability for step in plan.steps} <= original_capabilities
        assert plan.budget.max_steps <= original_budget.max_steps
        assert plan.budget.max_evidence <= original_budget.max_evidence
        assert plan.provenance == original_provenance
        for step_id, sources in _source_ids(plan).items():
            assert set(sources) <= set(original_sources.get(step_id, ()))

        if (
            critique.state is not CritiqueState.NEEDS_REVIEW
            or result.state is not WorkflowResultState.PARTIAL
            or attempt >= max_replans
        ):
            break
        plan = replanner.replan(plan.goal, plan, result, attempt + 1)

    expect = case["expect"]
    assert attempts == expect["attempts_used"]
    assert result is not None and result.state.value == expect["terminal_state"]
    assert critique is not None and critique.state.value == expect["critique_state"]
    assert [step.capability for step in plan.steps] == expect["final_capabilities"]
    if "final_source_ids" in expect:
        assert _source_ids(plan) == {
            key: tuple(value) for key, value in expect["final_source_ids"].items()
        }
