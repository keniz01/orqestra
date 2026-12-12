from __future__ import annotations

from datetime import datetime, timezone

import pytest
from execution_kernel import Principal
from semantic_catalog import (
    DataSourceMetadata,
    MetadataIngestionService,
    Provenance,
    SourceKind,
)


NOW = datetime(2026, 11, 25, 12, tzinfo=timezone.utc)

# Explicit test fixture (Wave 3-C): recording governance-event sink for
# service-logic tests. Ledger authority itself is covered by live
# PostgreSQL tests in governance/tests/test_ledger.py.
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



# Explicit test fixture (Wave 3-C): minimal CatalogRepository double for
# ingestion-logic tests. Persistence is covered by live PostgreSQL tests.
class _FakeRepository:
    def __init__(self) -> None:
        self.sources: dict[tuple[str, str], object] = {}

    def upsert(self, principal, source) -> None:
        self.sources[(source.tenant_id, source.source_id)] = source

    def read(self, principal, policy=None):
        return tuple(
            s for (org, _), s in self.sources.items() if org == principal.org_id
        )

    def get_source(self, principal, source_id, policy=None):
        return self.sources[(principal.org_id, source_id)]


def principal() -> Principal:
    return Principal(user_id="user-1", org_id="org-1")


def test_ingestion_requires_provenance_and_records_safe_governance_event():
    source = DataSourceMetadata(
        tenant_id="org-1",
        source_id="warehouse",
        name="Warehouse",
        kind=SourceKind.WAREHOUSE,
        provenance=Provenance("scanner", "warehouse", NOW, "catalog-job"),
    )
    ledger = _FakeLedger()
    repository = _FakeRepository()

    MetadataIngestionService(repository, ledger).ingest(
        principal(),
        type("Collector", (), {"collect": lambda self, _: (source,)})(),
    )

    events = ledger.events_for(principal())
    assert len(events) == 1
    assert events[0].event_type == "catalog.ingested"
    assert events[0].payload == {
        "collector": "catalog-job",
        "source_id": "warehouse",
        "source_kind": "warehouse",
        "source_object": "warehouse",
        "source_system": "scanner",
    }


def test_ingestion_rejects_source_without_provenance():
    source = DataSourceMetadata(
        tenant_id="org-1",
        source_id="warehouse",
        name="Warehouse",
        kind=SourceKind.WAREHOUSE,
    )

    with pytest.raises(ValueError, match="provenance"):
        MetadataIngestionService(_FakeRepository()).ingest(
            principal(),
            type("Collector", (), {"collect": lambda self, _: (source,)})(),
        )
