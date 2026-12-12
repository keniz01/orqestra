"""Production application factory for the governed read control service."""

from __future__ import annotations

import json
from collections.abc import Mapping

from control_api import (
    AsgiGovernedReadApplication,
    GovernedReadControl,
)
from control_api.audit import (
    GovernanceAuditSink,
    S3ObjectLockAuditSink,
    persist_kernel_audit,
)
from control_api.auth_flow import OidcSessionAuth
from control_api.oidc_client import AuthlibOidcClient, OidcClientConfiguration
from control_api.session_auth import SessionSecurityConfiguration
from control_api.session_store import OpaqueSessionStore
from control_api.query_executor import PostgresQueryExecutor
from control_api.observability import RequestMetrics
from control_api.settings import (
    embedding_provider_from_environment,
    is_production_environment,
    temporal_settings_from_environment,
)
from control_api.temporal_runtime import TemporalRuntime
from control_api.temporal_service import WorkflowBackendService
from control_api.settings import (
    read_setting as _read_setting,
    required_setting as _required_setting,
)
from connector_execution import Boto3SecretsManagerResolver
from execution_kernel import (
    ExecutionKernel,
    OpaPolicyEvaluator,
    OpaPolicyService,
    Principal,
    QueryPlan,
    TenantBinding,
    TenantBindingRegistry,
)
from governed_orchestrator import (
    GovernedReadOrchestrator,
    GovernedReadWorkflowService,
    PostgresCancellationStore,
    PostgresCheckpointStore,
    PostgresControlPlaneStore,
    PostgresGovernanceLedger,
    PostgresIdempotencyStore,
    PostgresLeaseStore,
    PostgresTaskRepository,
    PostgresWorkflowReportStore,
)
from memory_service import PostgresMemoryStore
from read_workflows import (
    AllowlistedPlanProvider,
    ContextAssembler,
    ContextPolicy,
    HttpTypedPlanGenerator,
    KernelCapabilityExecutor,
    KernelReadRequest,
    ModelReadWorkflowPlanner,
    ReferenceTypedPlanGenerator,
    TypedPlanGenerator,
)
from semantic_catalog import PostgresSemanticCatalog


class _ServerOwnedQueryBuilder:
    def __init__(self, database_id: str) -> None:
        self._database_id = database_id

    def build(self, principal: Principal, step) -> KernelReadRequest:
        del principal
        return KernelReadRequest(
            database_id=self._database_id,
            plan=QueryPlan("SELECT 1 AS governed_read"),
        )


def build_capability_executor(
    tenant_bindings: dict[tuple[str, str], TenantBinding],
    audit_sink: GovernanceAuditSink,
    database_id: str,
) -> tuple[KernelCapabilityExecutor, OpaPolicyService]:
    """Build the governed capability boundary shared by control and worker."""
    opa = OpaPolicyService.from_environment()
    policy = OpaPolicyEvaluator(
        opa,
        timeout_seconds=float(_required_setting("ORQESTRA_OPA_TIMEOUT", default="1.0")),
    )
    kernel = ExecutionKernel(
        tenants=TenantBindingRegistry(tenant_bindings),
        policy=policy,
        executor=PostgresQueryExecutor(Boto3SecretsManagerResolver()),
        audit_sink=lambda event: persist_kernel_audit(audit_sink, event),
    )
    executor = KernelCapabilityExecutor(
        kernel,
        {
            "catalog.search_semantic_metadata": _ServerOwnedQueryBuilder(database_id),
            "data.plan_read_query": _ServerOwnedQueryBuilder(database_id),
        },
    )
    return executor, opa


class _CatalogContextProvider:
    def __init__(self, database_dsn: str, embedding_provider=None) -> None:
        self._assembler = ContextAssembler(
            PostgresSemanticCatalog(
                database_dsn,
                embedding_provider=embedding_provider,
            ),
            PostgresMemoryStore(
                database_dsn,
                embedding_provider=embedding_provider,
            ),
        )

    def build(self, principal: Principal, goal: str):
        del goal
        return self._assembler.assemble(principal, ContextPolicy())


def create_application() -> AsgiGovernedReadApplication:
    """Build the service from server-owned environment and secret-file settings."""

    sessions = OpaqueSessionStore.from_environment()
    session_auth = OidcSessionAuth(
        AuthlibOidcClient(OidcClientConfiguration.from_environment()),
        sessions,
        SessionSecurityConfiguration.from_environment(),
    )
    auth = session_auth.session_resolver
    tenant_bindings = _tenant_bindings()
    database_id = _required_setting("ORQESTRA_DATABASE_ID", default="analytics")
    control_database_dsn = _required_setting("ORQESTRA_CONTROL_DATABASE_DSN")
    embedding_provider = embedding_provider_from_environment()
    control_store = PostgresControlPlaneStore(control_database_dsn)
    audit_sink = GovernanceAuditSink(control_store, _immutable_audit_sink())
    control_store.set_event_sink(audit_sink.append)
    capability_executor, opa = build_capability_executor(
        tenant_bindings, audit_sink, database_id
    )
    orchestrator = GovernedReadOrchestrator(
        tasks=PostgresTaskRepository(control_store),
        leases=PostgresLeaseStore(control_store),
        checkpoints=PostgresCheckpointStore(control_store),
        cancellations=PostgresCancellationStore(control_store),
        ledger=PostgresGovernanceLedger(control_store),
        executor=capability_executor,
        report_store=PostgresWorkflowReportStore(control_store),
    )
    provider_name = _required_setting("ORQESTRA_MODEL_PROVIDER", default="reference")
    model = _required_setting("ORQESTRA_MODEL", default="reference-v1")
    allowed_capabilities = frozenset(
        {
            "catalog.search_semantic_metadata",
            "data.plan_read_query",
        }
    )
    if provider_name == "reference":
        generators: dict[str, TypedPlanGenerator] = {"reference-v1": ReferenceTypedPlanGenerator()}
    elif provider_name == "http":
        generators = {
            model: HttpTypedPlanGenerator(
                endpoint=_required_setting("ORQESTRA_MODEL_ENDPOINT"),
                model=model,
                prompt_version=_required_setting(
                    "ORQESTRA_PROMPT_VERSION", default="goal-context-v1"
                ),
                api_key=_read_setting("ORQESTRA_MODEL_API_KEY") or None,
                allowed_capabilities=allowed_capabilities,
                timeout_seconds=float(
                    _required_setting("ORQESTRA_MODEL_TIMEOUT", default="10")
                ),
            )
        }
    else:
        raise ValueError("ORQESTRA_MODEL_PROVIDER is not allowlisted.")
    planner = ModelReadWorkflowPlanner(
        AllowlistedPlanProvider(
            provider=provider_name,
            model=model,
            prompt_version=_required_setting(
                "ORQESTRA_PROMPT_VERSION", default="goal-context-v1"
            ),
            generators=generators,
            allowed_capabilities=allowed_capabilities,
        )
    )
    legacy_service = GovernedReadWorkflowService(orchestrator, planner)
    temporal_settings = temporal_settings_from_environment()
    metrics = RequestMetrics()
    runtime: TemporalRuntime | None = None
    if temporal_settings.enabled:
        runtime = TemporalRuntime(temporal_settings)
        backend_service = WorkflowBackendService(
            backend=temporal_settings.backend,
            planner=planner,
            runtime=runtime,
            tasks=PostgresTaskRepository(control_store),
            reports=PostgresWorkflowReportStore(control_store),
            step_results=PostgresIdempotencyStore(control_store),
            ledger=PostgresGovernanceLedger(control_store),
            executor=capability_executor,
            shadow_recorder=lambda matched, _diffs: metrics.record_shadow(matched),
        )
        control = GovernedReadControl(
            backend_service,
            _CatalogContextProvider(control_database_dsn, embedding_provider),
            canceller=backend_service.cancel,
        )
    else:
        cancellation_store = PostgresCancellationStore(control_store)

        def _legacy_cancel(principal: Principal, trace_id: str) -> None:
            cancellation_store.request(principal.org_id, trace_id)

        control = GovernedReadControl(
            legacy_service,
            _CatalogContextProvider(control_database_dsn, embedding_provider),
            canceller=_legacy_cancel,
        )
    return AsgiGovernedReadApplication(
        control,
        auth,
        readiness_check=lambda: (
            bool(tenant_bindings)
            and control_store.check_ready()
            and opa.check_ready()
            and session_auth.sessions.check_ready()
            and (runtime is None or runtime.ready())
        ),
        shutdown_callback=runtime.close if runtime is not None else None,
        metrics=metrics,
        auth_service=session_auth,
        max_concurrent_requests=int(
            _required_setting("ORQESTRA_MAX_CONCURRENT_REQUESTS", default="32")
        ),
        max_body_bytes=int(
            _required_setting("ORQESTRA_MAX_REQUEST_BYTES", default="16384")
        ),
        max_goal_chars=int(
            _required_setting("ORQESTRA_MAX_GOAL_CHARS", default="2000")
        ),
    )


def _tenant_bindings() -> dict[tuple[str, str], TenantBinding]:
    raw = _read_setting("ORQESTRA_TENANT_DATABASES")
    if not raw:
        raise ValueError("ORQESTRA_TENANT_DATABASES or ORQESTRA_TENANT_DATABASES_FILE is required.")
    data = json.loads(raw, object_pairs_hook=_reject_duplicate_keys)
    if not isinstance(data, Mapping):
        raise ValueError("Tenant database configuration must be a JSON object.")
    bindings: dict[tuple[str, str], TenantBinding] = {}
    for org_id, databases in data.items():
        if not isinstance(org_id, str) or not org_id.strip():
            raise ValueError("Tenant organization IDs must be non-empty strings.")
        if not isinstance(databases, Mapping):
            raise ValueError("Each tenant database entry must be a JSON object.")
        for database_id, target in databases.items():
            if (
                not isinstance(database_id, str)
                or not database_id.strip()
                or not isinstance(target, str)
                or not target.strip()
            ):
                raise ValueError(
                    "Tenant database IDs and targets must be non-empty strings."
                )
            normalized_key = (org_id.strip(), database_id.strip())
            if normalized_key in bindings:
                raise ValueError(
                    "Tenant database configuration contains an ambiguous mapping."
                )
            bindings[normalized_key] = TenantBinding(
                normalized_key[0],
                normalized_key[1],
                f"{normalized_key[0]}:{normalized_key[1]}",
                target.strip(),
                secret_ref=f"connectors/{normalized_key[0]}/{normalized_key[1]}",
            )
    if not bindings:
        raise ValueError("Tenant database configuration must not be empty.")
    return bindings


def _reject_duplicate_keys(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate tenant database mapping: {key}.")
        result[key] = value
    return result


def _immutable_audit_sink():
    if not is_production_environment():
        return None
    return S3ObjectLockAuditSink.from_environment(
        bucket=_required_setting("ORQESTRA_AUDIT_WORM_BUCKET"),
        prefix=_required_setting("ORQESTRA_AUDIT_WORM_PREFIX", default="orqestra-audit"),
        endpoint_url=_read_setting("ORQESTRA_AUDIT_WORM_ENDPOINT") or None,
        region_name=_required_setting("ORQESTRA_AUDIT_WORM_REGION", default="us-east-1"),
        retention_days=int(
            _required_setting("ORQESTRA_AUDIT_WORM_RETENTION_DAYS", default="2555")
        ),
    )


_app: AsgiGovernedReadApplication | None = None


def __getattr__(name: str):
    # Lazy ``app`` for uvicorn (``control_api.server:app``) so importing this
    # module for shared composition helpers (e.g. the Temporal worker) does
    # not construct the full HTTP application as a side effect.
    global _app
    if name == "app":
        if _app is None:
            _app = create_application()
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
