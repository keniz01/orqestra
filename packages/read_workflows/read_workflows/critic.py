"""Deterministic critique of assembled governed read results."""

from __future__ import annotations

from .contracts import (
    CritiqueState,
    ReadWorkflowPlan,
    ReadWorkflowResult,
    WorkflowCritique,
)


class EvidenceCritic:
    """Accept results only when evidence and confidence clear the thresholds."""

    def __init__(
        self,
        *,
        accept_threshold: float = 0.75,
        reject_threshold: float = 0.25,
    ) -> None:
        if not 0 <= reject_threshold < accept_threshold <= 1:
            raise ValueError(
                "thresholds must satisfy 0 <= reject_threshold < accept_threshold <= 1"
            )
        self._accept_threshold = accept_threshold
        self._reject_threshold = reject_threshold

    def critique(
        self, plan: ReadWorkflowPlan, result: ReadWorkflowResult
    ) -> WorkflowCritique:
        del plan
        if not result.evidence:
            return WorkflowCritique(
                state=CritiqueState.REJECTED,
                reason="No provenance record was attached to the result.",
                confidence=result.confidence,
            )
        if result.confidence is None:
            return WorkflowCritique(
                state=CritiqueState.NEEDS_REVIEW,
                reason="Confidence is missing from the result.",
            )
        if result.confidence < self._reject_threshold:
            return WorkflowCritique(
                state=CritiqueState.REJECTED,
                reason="Confidence is below the rejection threshold.",
                confidence=result.confidence,
            )
        if result.confidence < self._accept_threshold:
            return WorkflowCritique(
                state=CritiqueState.NEEDS_REVIEW,
                reason="Confidence is below the acceptance threshold.",
                confidence=result.confidence,
            )
        return WorkflowCritique(
            state=CritiqueState.ACCEPTED,
            reason="Evidence and confidence requirements were satisfied.",
            confidence=result.confidence,
        )
