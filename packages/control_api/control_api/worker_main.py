"""Temporal worker entrypoint: ``python -m control_api.worker_main``.

Hosts ``GovernedReadWorkflow`` with the same governed capability boundary as
the control service (OPA + kernel + server-owned secret resolution), the
PostgreSQL step-result/idempotency store, and the fail-closed audit sink
(PostgreSQL ledger plus immutable WORM delivery when configured).
"""

from __future__ import annotations

import asyncio

from temporalio.client import Client

from governed_orchestrator import (
    PostgresControlPlaneStore,
    PostgresIdempotencyStore,
)
from semantic_catalog import PostgresSemanticCatalog
from temporal_workflows import GovernedActivities, create_governed_worker

from .audit import GovernanceAuditSink
from .operations import operational_health_check
from .server import _immutable_audit_sink, build_capability_executor
from .tenant_registry import PostgresTenantBindingRepository
from .tenant_convergence import TenantBindingConvergence
from execution_kernel import TenantBindingRegistry
from .settings import (
    embedding_provider_from_environment,
    required_setting,
    temporal_settings_from_environment,
)


async def _run() -> None:
    settings = temporal_settings_from_environment()
    if not settings.enabled:
        raise SystemExit(
            "Temporal worker requires ORQESTRA_WORKFLOW_BACKEND=shadow|temporal"
        )
    control_store = PostgresControlPlaneStore(
        required_setting("ORQESTRA_CONTROL_DATABASE_DSN")
    )
    audit_sink = GovernanceAuditSink(control_store, _immutable_audit_sink())
    control_store.set_event_sink(audit_sink.append)
    catalog = PostgresSemanticCatalog(
        required_setting("ORQESTRA_CONTROL_DATABASE_DSN"),
        embedding_provider=embedding_provider_from_environment(),
    )
    tenant_repository = PostgresTenantBindingRepository(
        required_setting("ORQESTRA_CONTROL_DATABASE_DSN")
    )
    tenant_registry = TenantBindingRegistry(tenant_repository)
    convergence = TenantBindingConvergence(
        tenant_registry,
        tenant_repository,
        tenant_repository.list_org_ids,
    )
    executor, _opa, _kernel = build_capability_executor(
        tenant_repository,
        audit_sink,
        catalog,
        registry=tenant_registry,
    )
    convergence.start()
    activities = GovernedActivities(
        executor=executor,
        idempotency=PostgresIdempotencyStore(control_store),
        audit_sink=audit_sink,
        health_check=lambda request: operational_health_check(
            request,
            catalog=catalog,
            verify_audit_chain=control_store.verify_audit_chain,
            audit_sink=audit_sink.append,
        ),
    )
    client = await Client.connect(
        settings.address,
        namespace=settings.namespace,
        api_key=settings.api_key,
        tls=settings.tls_config,
    )
    worker = create_governed_worker(
        client, activities=activities, task_queue=settings.task_queue
    )
    try:
        async with worker:
            await asyncio.Event().wait()
    finally:
        convergence.close()


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
