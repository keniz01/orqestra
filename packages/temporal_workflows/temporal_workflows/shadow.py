"""Shadow verification between the legacy caller and the Temporal workflow."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .contracts import GovernedWorkflowOutcome


@dataclass(frozen=True)
class ShadowVerificationReport:
    """Explicit comparison result; differences are listed, never synthesized away."""

    workflow_id: str
    matched: bool
    differences: tuple[str, ...]


def shadow_verify(
    *,
    workflow_id: str,
    legacy_steps: Sequence[tuple[str, str]],
    temporal: GovernedWorkflowOutcome,
) -> ShadowVerificationReport:
    """Compare legacy (step_id, state) pairs against the Temporal outcome.

    Order, membership, and per-step state must all match. Any divergence is
    reported by step so the migration window can reject cutover explicitly.
    """
    differences: list[str] = []
    temporal_steps = tuple((step.step_id, step.state) for step in temporal.steps)
    legacy = tuple(legacy_steps)
    if temporal.workflow_id != workflow_id:
        differences.append(
            f"workflow identity differs: legacy={workflow_id} temporal={temporal.workflow_id}"
        )
    if len(legacy) != len(temporal_steps):
        differences.append(
            f"step count differs: legacy={len(legacy)} temporal={len(temporal_steps)}"
        )
    for index, (expected, actual) in enumerate(zip(legacy, temporal_steps)):
        if expected != actual:
            differences.append(
                f"step {index} differs: legacy={expected} temporal={actual}"
            )
    if temporal.terminal_status != "completed":
        differences.append(
            f"temporal workflow did not complete: status={temporal.terminal_status}"
        )
    return ShadowVerificationReport(
        workflow_id=workflow_id,
        matched=not differences,
        differences=tuple(differences),
    )
