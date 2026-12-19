from __future__ import annotations

import pytest
from read_workflows import (
    Evidence,
    EvidenceCritic,
    ReadPlanStep,
    ReadWorkflowPlan,
    ReadWorkflowResult,
    WorkflowResultState,
)


def plan() -> ReadWorkflowPlan:
    return ReadWorkflowPlan(
        goal="show revenue",
        steps=(ReadPlanStep("discover", "catalog.search_semantic_metadata", {}),),
    )


def result(
    *, evidence: bool = True, confidence: float | None = 0.9
) -> ReadWorkflowResult:
    return ReadWorkflowResult(
        state=WorkflowResultState.PARTIAL,
        evidence=(
            (
                Evidence(
                    source="warehouse",
                    reference="table:revenue",
                    capability="data.plan_read_query",
                ),
            )
            if evidence
            else ()
        ),
        confidence=confidence,
    )


def test_accepts_high_confidence_evidence():
    critique = EvidenceCritic().critique(plan(), result())

    assert critique.state.value == "accepted"


def test_rejects_results_without_evidence():
    critique = EvidenceCritic().critique(plan(), result(evidence=False))

    assert critique.state.value == "rejected"


def test_needs_review_for_missing_or_middling_confidence():
    critic = EvidenceCritic()

    assert critic.critique(plan(), result(confidence=None)).state.value == "needs_review"
    assert critic.critique(plan(), result(confidence=0.5)).state.value == "needs_review"


def test_rejects_confidence_below_the_rejection_threshold():
    critique = EvidenceCritic().critique(plan(), result(confidence=0.1))

    assert critique.state.value == "rejected"


def test_thresholds_must_be_ordered():
    with pytest.raises(ValueError):
        EvidenceCritic(accept_threshold=0.2, reject_threshold=0.8)
