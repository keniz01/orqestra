"""Scheduled operational health checks for the control plane."""

from __future__ import annotations

from collections.abc import Callable

from execution_kernel import Principal
from governance import GovernanceEvent
from semantic_catalog import CatalogPolicy, PostgresSemanticCatalog
from temporal_workflows import OperationalHealthOutcome, OperationalHealthRequest


def operational_health_check(
    request: OperationalHealthRequest,
    *,
    catalog: PostgresSemanticCatalog,
    verify_audit_chain: Callable[[Principal], None],
    audit_sink: Callable[[GovernanceEvent], None],
) -> OperationalHealthOutcome:
    """Check catalog freshness and audit-chain integrity, then record findings."""

    principal = Principal(user_id=request.user_id, org_id=request.org_id)
    sources = catalog.read(principal, CatalogPolicy())
    stale_sources = sum(
        1
        for source in sources
        if source.freshness is None or not source.freshness.is_fresh()
    )
    try:
        verify_audit_chain(principal)
        audit_chain_ok = True
    except Exception:
        audit_chain_ok = False
    healthy = audit_chain_ok and stale_sources == 0
    audit_sink(
        GovernanceEvent(
            org_id=principal.org_id,
            event_type="operations.health_checked",
            actor_user_id=principal.user_id,
            decision="allow" if healthy else "deny",
            reason="Operational health check completed.",
            capability="operations.health",
            payload={
                "schedule_id": request.schedule_id,
                "stale_sources": stale_sources,
                "audit_chain_ok": audit_chain_ok,
            },
        )
    )
    return OperationalHealthOutcome(
        org_id=principal.org_id,
        stale_sources=stale_sources,
        audit_chain_ok=audit_chain_ok,
    )
