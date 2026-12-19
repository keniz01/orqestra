"""Bounded replanning that narrows, never broadens, a governed read plan."""

from __future__ import annotations

from .contracts import ReadPlanStep, ReadWorkflowPlan, ReadWorkflowResult


class NarrowingReadWorkflowReplanner:
    """Halve the read scope on each attempt and drop it once it is minimal.

    Capabilities, budgets, and provenance are carried over unchanged, so the
    replacement plan can only ever request less than the previous one.
    """

    def replan(
        self,
        goal: str,
        previous: ReadWorkflowPlan,
        result: ReadWorkflowResult,
        attempt: int,
    ) -> ReadWorkflowPlan:
        if attempt < 1:
            raise ValueError("attempt must be positive")
        del goal, result
        steps: list[ReadPlanStep] = []
        for step in previous.steps:
            source_ids = step.arguments.get("source_ids")
            if source_ids is None:
                steps.append(step)
                continue
            if not isinstance(source_ids, (list, tuple)):
                steps.append(step)
                continue
            narrowed = tuple(source_ids)[: max(1, len(source_ids) // 2)]
            if len(narrowed) == len(source_ids) and len(source_ids) == 1:
                continue
            steps.append(
                ReadPlanStep(
                    step.step_id,
                    step.capability,
                    {**step.arguments, "source_ids": narrowed},
                )
            )
        if not steps:
            return previous
        return ReadWorkflowPlan(
            goal=previous.goal,
            steps=tuple(steps),
            budget=previous.budget,
            provenance=previous.provenance,
        )
