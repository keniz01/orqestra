"""Tenant-scoped persistence for semantic catalog facts."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Protocol

from execution_kernel import Principal

from .catalog import CatalogPolicy
from .models import Classification, Freshness, Provenance
from .semantic_models import (
    BusinessMetric,
    LineageEdge,
    SemanticEntity,
    SemanticRelationship,
)


class SemanticFactRepository(Protocol):
    def put_entity(self, principal: Principal, value: SemanticEntity) -> None:
        ...

    def put_relationship(
        self,
        principal: Principal,
        value: SemanticRelationship,
    ) -> None:
        ...

    def put_metric(self, principal: Principal, value: BusinessMetric) -> None:
        ...

    def put_lineage(self, principal: Principal, value: LineageEdge) -> None:
        ...

    def read_entities(
        self, principal: Principal, policy: CatalogPolicy | None = None
    ) -> tuple[SemanticEntity, ...]:
        ...


def _fact_json(value: object) -> str:
    if isinstance(value, SemanticEntity):
        data: dict[str, Any] = {
            "tenant_id": value.tenant_id,
            "entity_id": value.entity_id,
            "name": value.name,
            "description": value.description,
        }
    elif isinstance(value, SemanticRelationship):
        data = {
            "tenant_id": value.tenant_id,
            "relationship_id": value.relationship_id,
            "from_entity_id": value.from_entity_id,
            "to_entity_id": value.to_entity_id,
            "relationship_type": value.relationship_type,
            "description": value.description,
        }
    elif isinstance(value, BusinessMetric):
        data = {
            "tenant_id": value.tenant_id,
            "metric_id": value.metric_id,
            "name": value.name,
            "definition": value.definition,
            "description": value.description,
        }
    elif isinstance(value, LineageEdge):
        data = {
            "tenant_id": value.tenant_id,
            "lineage_id": value.lineage_id,
            "upstream": value.upstream,
            "downstream": value.downstream,
            "transformation": value.transformation,
        }
    else:
        raise TypeError("unsupported semantic fact")
    data.update(
        {
            "classification": int(value.classification),
            "provenance": _provenance_json(value.provenance),
            "freshness": _freshness_json(value.freshness),
        }
    )
    return json.dumps(data, separators=(",", ":"), sort_keys=True)


def _provenance_json(value: Provenance | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {
        "source_system": value.source_system,
        "source_object": value.source_object,
        "collected_at": value.collected_at.isoformat(),
        "collector": value.collector,
    }


def _freshness_json(value: Freshness | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {
        "last_refreshed_at": value.last_refreshed_at.isoformat(),
        "max_age_seconds": value.max_age.total_seconds(),
    }


def _common(data: dict[str, Any]) -> dict[str, Any]:
    provenance = data.get("provenance")
    freshness = data.get("freshness")
    return {
        "tenant_id": str(data["tenant_id"]),
        "classification": Classification(int(data["classification"])),
        "provenance": (
            Provenance(
                str(provenance["source_system"]),
                str(provenance["source_object"]),
                datetime.fromisoformat(str(provenance["collected_at"])),
                str(provenance["collector"]),
            )
            if provenance is not None
            else None
        ),
        "freshness": (
            Freshness(
                datetime.fromisoformat(str(freshness["last_refreshed_at"])),
                timedelta(seconds=float(freshness["max_age_seconds"])),
            )
            if freshness is not None
            else None
        ),
    }


def _entity_from_json(value: str) -> SemanticEntity:
    data = json.loads(value)
    return SemanticEntity(entity_id=str(data["entity_id"]), name=str(data["name"]), description=str(data["description"]), **_common(data))


def _relationship_from_json(value: str) -> SemanticRelationship:
    data = json.loads(value)
    return SemanticRelationship(
        relationship_id=str(data["relationship_id"]),
        from_entity_id=str(data["from_entity_id"]),
        to_entity_id=str(data["to_entity_id"]),
        relationship_type=str(data["relationship_type"]),
        description=str(data["description"]),
        **_common(data),
    )


def _metric_from_json(value: str) -> BusinessMetric:
    data = json.loads(value)
    return BusinessMetric(
        metric_id=str(data["metric_id"]),
        name=str(data["name"]),
        definition=str(data["definition"]),
        description=str(data["description"]),
        **_common(data),
    )


def _lineage_from_json(value: str) -> LineageEdge:
    data = json.loads(value)
    return LineageEdge(
        lineage_id=str(data["lineage_id"]),
        upstream=str(data["upstream"]),
        downstream=str(data["downstream"]),
        transformation=str(data["transformation"]),
        **_common(data),
    )
