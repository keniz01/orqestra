from __future__ import annotations

from control_api.operations import operational_health_check
from semantic_catalog import Freshness, DataSourceMetadata, Provenance, SourceKind
from temporal_workflows import OperationalHealthRequest

from datetime import datetime, timedelta, timezone

NOW = datetime.now(timezone.utc)


def _source(source_id: str, *, freshness: Freshness | None) -> DataSourceMetadata:
    return DataSourceMetadata(
        tenant_id="org-1",
        source_id=source_id,
        name=source_id,
        kind=SourceKind.WAREHOUSE,
        provenance=Provenance("scanner", source_id, NOW, "catalog-job"),
        freshness=freshness,
        tables=(),
    )


class _Catalog:
    def __init__(self, sources):
        self.sources = sources
        self.principals = []

    def read(self, principal, policy=None):
        self.principals.append(principal)
        return self.sources


def _request():
    return OperationalHealthRequest(
        org_id="org-1", user_id="user-1", schedule_id="sched-1"
    )


def test_health_check_reports_a_clean_tenant():
    events = []
    catalog = _Catalog(
        [
            _source(
                "warehouse",
                freshness=Freshness(NOW, timedelta(days=1)),
            )
        ]
    )

    outcome = operational_health_check(
        _request(),
        catalog=catalog,
        verify_audit_chain=lambda principal: None,
        audit_sink=events.append,
    )

    assert outcome.stale_sources == 0
    assert outcome.audit_chain_ok is True
    assert catalog.principals[0].org_id == "org-1"
    assert events[0].decision == "allow"
    assert events[0].payload["stale_sources"] == 0


def test_health_check_counts_stale_sources_and_a_broken_chain():
    events = []
    catalog = _Catalog(
        [
            _source(
                "stale",
                freshness=Freshness(NOW - timedelta(days=3), timedelta(hours=1)),
            ),
            _source("unknown", freshness=None),
        ]
    )

    def broken_chain(principal):
        raise RuntimeError("chain mismatch")

    outcome = operational_health_check(
        _request(),
        catalog=catalog,
        verify_audit_chain=broken_chain,
        audit_sink=events.append,
    )

    assert outcome.stale_sources == 2
    assert outcome.audit_chain_ok is False
    assert events[0].decision == "deny"
    assert events[0].payload["audit_chain_ok"] is False


def test_health_check_propagates_catalog_failures():
    class _Failing:
        def read(self, principal, policy=None):
            raise RuntimeError("catalog unavailable")

    try:
        operational_health_check(
            _request(),
            catalog=_Failing(),
            verify_audit_chain=lambda principal: None,
            audit_sink=lambda event: None,
        )
    except RuntimeError as exc:
        assert "catalog unavailable" in str(exc)
    else:
        raise AssertionError("catalog failure must propagate")
