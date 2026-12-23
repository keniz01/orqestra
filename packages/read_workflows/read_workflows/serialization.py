"""Canonical serialization for governed capability results.

One format serves workflow checkpoints and the Temporal step-result store:
results cross process and storage boundaries as plain JSON-compatible dicts,
never as live objects whose shape could drift between writer and reader.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from .contracts import (
    CapabilityResultState,
    Evidence,
    GovernedCapabilityResult,
    PlanProvenance,
)


def serialize_evidence(item: Evidence) -> dict[str, object]:
    return {
        "source": item.source,
        "reference": item.reference,
        "capability": item.capability,
        "observed_at": item.observed_at.isoformat(),
        "metadata": dict(item.metadata),
        "query_hash": item.query_hash,
    }


def deserialize_evidence(raw: Mapping[str, object]) -> Evidence:
    metadata = raw.get("metadata", {})
    query_hash = raw.get("query_hash")
    return Evidence(
        source=str(raw["source"]),
        reference=str(raw["reference"]),
        capability=str(raw["capability"]),
        observed_at=datetime.fromisoformat(str(raw["observed_at"])),
        metadata=dict(metadata) if isinstance(metadata, Mapping) else {},
        query_hash=str(query_hash) if query_hash is not None else None,
    )


def serialize_plan_provenance(provenance: PlanProvenance) -> dict[str, object]:
    return {
        "provider": provenance.provider,
        "model": provenance.model,
        "prompt_version": provenance.prompt_version,
        "context_references": list(provenance.context_references),
    }


def deserialize_plan_provenance(raw: Mapping[str, object]) -> PlanProvenance:
    references = raw.get("context_references", [])
    return PlanProvenance(
        provider=str(raw["provider"]),
        model=str(raw["model"]),
        prompt_version=str(raw["prompt_version"]),
        context_references=(
            tuple(str(item) for item in references)
            if isinstance(references, (list, tuple))
            else ()
        ),
    )


def serialize_governed_capability_result(
    result: GovernedCapabilityResult,
) -> dict[str, object]:
    return {
        "step_id": result.step_id,
        "capability": result.capability,
        "state": result.state.value,
        "value": result.value,
        "confidence": result.confidence,
        "query_hash": result.query_hash,
        "evidence": [serialize_evidence(item) for item in result.evidence],
    }


def deserialize_governed_capability_result(
    raw: Mapping[str, object],
) -> GovernedCapabilityResult:
    raw_evidence = raw.get("evidence", [])
    if not isinstance(raw_evidence, list):
        raise ValueError("Serialized evidence must be a list.")
    evidence = []
    for item in raw_evidence:
        if not isinstance(item, Mapping):
            raise ValueError("Serialized evidence entries must be objects.")
        evidence.append(deserialize_evidence(item))
    confidence_value = raw.get("confidence")
    if confidence_value is not None and not isinstance(confidence_value, (int, float)):
        raise ValueError("Serialized confidence must be a number.")
    query_hash_value = raw.get("query_hash")
    if query_hash_value is not None and not isinstance(query_hash_value, str):
        raise ValueError("Serialized query_hash must be a string.")
    return GovernedCapabilityResult(
        step_id=str(raw["step_id"]),
        capability=str(raw["capability"]),
        state=CapabilityResultState(str(raw["state"])),
        value=raw.get("value"),
        confidence=(
            float(confidence_value) if confidence_value is not None else None
        ),
        query_hash=query_hash_value,
        evidence=tuple(evidence),
    )
