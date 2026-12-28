from __future__ import annotations

import pytest

from temporal_workflows import (
    GovernedWorkflowOutcome,
    GovernedWorkflowRequest,
    StepOutcome,
    StepRequest,
    shadow_verify,
    temporal_workflow_id,
)


@pytest.mark.parametrize(
    ("org_id", "workflow_id", "expected"),
    [
        ("org-1", "task-1", "orqestra:org-1:task-1"),
        (" org-2 ", " task-9 ", "orqestra:org-2:task-9"),
    ],
)
def test_temporal_workflow_id_derives_from_tenant_and_workflow_identity(
    org_id: str, workflow_id: str, expected: str
):
    assert temporal_workflow_id(org_id, workflow_id) == expected


def test_temporal_workflow_id_is_tenant_scoped():
    assert temporal_workflow_id("org-1", "task-1") != temporal_workflow_id(
        "org-2", "task-1"
    )


@pytest.mark.parametrize(
    ("org_id", "workflow_id"),
    [
        ("", "task-1"),
        ("  ", "task-1"),
        ("org-1", ""),
        ("org-1:spi", "task-1"),
        ("org-1", "task:1"),
        ("org 1", "task-1"),
        ("org-1", "task 1"),
    ],
)
def test_temporal_workflow_id_rejects_ambiguous_or_spoofable_parts(
    org_id: str, workflow_id: str
):
    with pytest.raises(ValueError):
        temporal_workflow_id(org_id, workflow_id)


def outcome(
    workflow_id: str = "task-1",
    steps: tuple[tuple[str, str], ...] = (("s1", "succeeded"), ("s2", "succeeded")),
    status: str = "completed",
) -> GovernedWorkflowOutcome:
    return GovernedWorkflowOutcome(
        workflow_id=workflow_id,
        steps=tuple(
            StepOutcome(step_id=step_id, capability="cap", state=state)
            for step_id, state in steps
        ),
        terminal_status=status,
    )


def test_shadow_verify_matches_identical_outcomes():
    report = shadow_verify(
        workflow_id="task-1",
        legacy_steps=(("s1", "succeeded"), ("s2", "succeeded")),
        temporal=outcome(),
    )

    assert report.matched
    assert report.differences == ()


def test_shadow_verify_reports_missing_and_diverged_steps():
    report = shadow_verify(
        workflow_id="task-1",
        legacy_steps=(("s1", "succeeded"), ("s2", "failed")),
        temporal=outcome(steps=(("s1", "succeeded"),)),
    )

    assert not report.matched
    assert any("step count differs" in difference for difference in report.differences)


def test_shadow_verify_reports_state_and_identity_divergence():
    report = shadow_verify(
        workflow_id="task-1",
        legacy_steps=(("s1", "succeeded"), ("s2", "succeeded")),
        temporal=outcome(
            workflow_id="task-2",
            steps=(("s1", "succeeded"), ("s2", "failed")),
            status="failed",
        ),
    )

    assert not report.matched
    joined = "\n".join(report.differences)
    assert "workflow identity differs" in joined
    assert "step 1 differs" in joined
    assert "did not complete" in joined


def test_workflow_request_round_trips_through_the_data_converter():
    from temporalio.converter import DataConverter

    request = GovernedWorkflowRequest(
        org_id="org-1",
        user_id="user-1",
        roles=("viewer",),
        workflow_id="wf-1",
        steps=(
            StepRequest(
                "s1", "catalog.search_semantic_metadata", {"goal": "compare revenue"}
            ),
        ),
    )
    converter = DataConverter.default.payload_converter
    decoded = converter.from_payloads(
        converter.to_payloads([request]), [GovernedWorkflowRequest]
    )[0]
    assert decoded == request


def test_workflow_request_rejects_duplicate_steps_and_oversized_arguments():
    duplicate = StepRequest("s1", "capability", {})
    with pytest.raises(ValueError, match="step_id values"):
        GovernedWorkflowRequest(
            org_id="org-1",
            user_id="user-1",
            roles=("viewer",),
            workflow_id="wf-1",
            steps=(duplicate, duplicate),
        )

    with pytest.raises(ValueError, match="maximum text length"):
        StepRequest("s1", "capability", {"description": "x" * 16_385})


def test_step_request_rejects_direct_sensitive_inputs():
    with pytest.raises(ValueError, match="must not contain direct"):
        StepRequest("s1", "capability", {"query": "select 1"})
