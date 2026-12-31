"""Production application factory for the governed read control service."""

from __future__ import annotations

from collections.abc import Mapping

from control_api import (
    ApprovalCoordinator,
    ApprovalInboxControl,
    AsgiGovernedReadApplication,
    GovernedReadControl,
    RedisTenantExecutionQuota,
)
from approval_plane import PostgresApprovalRepository
from control_api.audit import (
    GovernanceAuditSink,
    ObservedAuditSink,
    S3ObjectLockAuditSink,
    persist_kernel_audit,
)
from control_api.auth_flow import OidcSessionAuth
from control_api.directory import (
    ScimCredentials,
    ScimUserService,
    SessionRevocations,
)
from control_api.expert_sql import ExpertQueryControl
from control_api.mcp_endpoint import McpHttpEndpoint
from control_api.model_routing import model_plan_provider_from_environment
from control_api.oidc_client import AuthlibOidcClient, OidcClientConfiguration
from control_api.schedule_temporal import TemporalScheduleBackend
from control_api.schedules import PostgresScheduleRepository, ScheduleService
from control_api.session_auth import SessionSecurityConfiguration
from control_api.session_store import OpaqueSessionStore
from control_api.query_executor import PostgresQueryExecutor
from control_api.observability import RequestMetrics
from control_api.settings import (
    bounded_float_setting,
    bounded_int_setting,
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
    DelegationTokenVerifier,
    ExecutionKernel,
    McpGovernedReadServer,
    OpaPolicyEvaluator,
    OpaPolicyService,
    Principal,
    TenantBinding,
    TenantBindingRegistry,
    TenantBindingRepository,
)
from governed_orchestrator import (
    PostgresAgentRegistry,
    PostgresControlPlaneStore,
    PostgresGovernanceLedger,
    PostgresIdempotencyStore,
    PostgresTaskRepository,
    PostgresWorkflowReportStore,
)
from memory_service import MemoryClassification, PostgresMemoryStore
from read_workflows import (
    CatalogMetadataSearch,
    CatalogReadPlanBuilder,
    ContextAssembler,
    ContextPolicy,
    EvidenceCritic,
    GovernedCapabilityRouter,
    KernelCapabilityExecutor,
    ModelReadWorkflowPlanner,
    NarrowingReadWorkflowReplanner,
    SourceDatabaseResolver,
)
from semantic_catalog import PostgresSemanticCatalog
from .tenant_registry import PostgresTenantBindingRepository
from .tenant_convergence import TenantBindingConvergence


def build_capability_executor(
    tenant_bindings: dict[tuple[str, str], TenantBinding] | TenantBindingRepository,
    audit_sink: GovernanceAuditSink,
    catalog: PostgresSemanticCatalog,
    metrics: RequestMetrics | None = None,
    registry: TenantBindingRegistry | None = None,
) -> tuple[GovernedCapabilityRouter, OpaPolicyService, ExecutionKernel]:
    """Build the governed capability boundary shared by control and worker."""
    opa = OpaPolicyService.from_environment()
    policy = OpaPolicyEvaluator(
        opa,
        timeout_seconds=bounded_float_setting(
            "ORQESTRA_OPA_TIMEOUT",
            default="1.0",
            minimum=0.1,
            maximum=60,
        ),
        decision_recorder=metrics.record_policy if metrics is not None else None,
    )
    registry = registry or TenantBindingRegistry(tenant_bindings)
    kernel = ExecutionKernel(
        tenants=registry,
        policy=policy,
        executor=PostgresQueryExecutor(Boto3SecretsManagerResolver()),
        audit_sink=lambda event: persist_kernel_audit(audit_sink, event),
    )
    source_databases = SourceDatabaseResolver(
        lambda org_id: (
            binding.database_id
            for binding in registry.list_active_bindings(Principal("runtime", org_id))
        )
    )
    data_reads = KernelCapabilityExecutor(
        kernel,
        {
            "data.plan_read_query": CatalogReadPlanBuilder(
                catalog, source_databases.resolve
            )
        },
    )
    executor = GovernedCapabilityRouter(
        {
            "catalog.search_semantic_metadata": CatalogMetadataSearch(catalog),
            "data.plan_read_query": data_reads,
        }
    )
    return executor, opa, kernel


class _CatalogContextProvider:
    def __init__(self, catalog: PostgresSemanticCatalog, memory: PostgresMemoryStore) -> None:
        self._assembler = ContextAssembler(catalog, memory)

    def build(self, principal: Principal, goal: str):
        del goal
        return self._assembler.assemble(principal, ContextPolicy())


def create_application() -> AsgiGovernedReadApplication:
    """Build the service from server-owned environment and secret-file settings."""

    metrics = RequestMetrics()
    sessions = OpaqueSessionStore.from_environment()
    revocations = SessionRevocations(
        sessions.backend, ttl_seconds=sessions.ttl_seconds
    )
    session_auth = OidcSessionAuth(
        AuthlibOidcClient(OidcClientConfiguration.from_environment()),
        sessions,
        SessionSecurityConfiguration.from_environment(),
        revocations=revocations,
    )
    auth = session_auth.session_resolver
    control_database_dsn = _required_setting("ORQESTRA_CONTROL_DATABASE_DSN")
    embedding_provider = embedding_provider_from_environment()
    catalog = PostgresSemanticCatalog(
        control_database_dsn,
        embedding_provider=embedding_provider,
    )
    control_store = PostgresControlPlaneStore(control_database_dsn)
    tenant_repository = PostgresTenantBindingRepository(control_database_dsn)
    tenant_registry = TenantBindingRegistry(tenant_repository)
    convergence = TenantBindingConvergence(
        tenant_registry,
        tenant_repository,
        tenant_repository.list_org_ids,
        interval_seconds=bounded_float_setting(
            "ORQESTRA_TENANT_RECONCILIATION_INTERVAL",
            default="5",
            minimum=0.5,
            maximum=300,
        ),
        observer=metrics.record_binding_event,
    )
    audit_sink = GovernanceAuditSink(
        control_store, _immutable_audit_sink(metrics)
    )
    control_store.set_event_sink(audit_sink.append)
    approval_repository = PostgresApprovalRepository(
        control_database_dsn, event_sink=audit_sink.append
    )
    approvals = ApprovalInboxControl(approval_repository)
    approval_coordinator = ApprovalCoordinator(approval_repository)
    scim_credentials = ScimCredentials.from_environment()
    scim = (
        ScimUserService(
            control_store,
            scim_credentials,
            revocations,
            audit_sink=audit_sink.append,
        )
        if scim_credentials is not None
        else None
    )
    capability_executor, opa, kernel = build_capability_executor(
        tenant_repository, audit_sink, catalog, metrics, tenant_registry
    )
    convergence.start()
    planner = ModelReadWorkflowPlanner(
        model_plan_provider_from_environment(
            tenant_repository.list_org_ids(),
            observer=metrics.record_provider_event,
        )
    )
    mcp = _mcp_endpoint(kernel, control_store, audit_sink)
    temporal_settings = temporal_settings_from_environment()
    runtime = TemporalRuntime(temporal_settings)
    approval_required = frozenset(
        capability.strip()
        for capability in _read_setting(
            "ORQESTRA_APPROVAL_REQUIRED_CAPABILITIES"
        ).split(",")
        if capability.strip()
    )
    ledger = PostgresGovernanceLedger(control_store)
    backend_service = WorkflowBackendService(
        backend=temporal_settings.backend,
        planner=planner,
        runtime=runtime,
        tasks=PostgresTaskRepository(control_store),
        reports=PostgresWorkflowReportStore(control_store),
        step_results=PostgresIdempotencyStore(control_store),
        ledger=ledger,
        executor=capability_executor,
        critic=EvidenceCritic(),
        replanner=NarrowingReadWorkflowReplanner(),
        max_replans=bounded_int_setting(
            "ORQESTRA_MAX_REPLANS",
            default="1",
            minimum=0,
            maximum=10,
        ),
        approvals=approval_coordinator,
        approval_required=approval_required,
        approval_ttl_seconds=bounded_int_setting(
            "ORQESTRA_APPROVAL_TTL_SECONDS",
            default="3600",
            minimum=1,
            maximum=604_800,
        ),
        shadow_recorder=lambda matched, _diffs: metrics.record_shadow(matched),
        outcome_recorder=metrics.record_workflow,
    )
    memory_store = PostgresMemoryStore(
        control_database_dsn,
        embedding_provider=embedding_provider,
    )
    context_provider = _CatalogContextProvider(catalog, memory_store)
    schedules = ScheduleService(
        PostgresScheduleRepository(control_database_dsn),
        TemporalScheduleBackend(runtime, task_queue=temporal_settings.task_queue),
        planner=planner,
        context=context_provider,
        audit_sink=audit_sink.append,
        approval_required=approval_required,
        allowed_roles=_schedule_roles(),
    )
    max_concurrent_executions_per_tenant = bounded_int_setting(
        "ORQESTRA_MAX_CONCURRENT_EXECUTIONS_PER_TENANT",
        default="4",
        minimum=1,
        maximum=1_024,
    )
    control = GovernedReadControl(
        backend_service,
        context_provider,
        canceller=backend_service.cancel,
        max_concurrent_executions_per_tenant=max_concurrent_executions_per_tenant,
        execution_quota=RedisTenantExecutionQuota(
            sessions.command_backend,
            max_concurrent_executions_per_tenant,
            lease_ttl_seconds=bounded_int_setting(
                "ORQESTRA_EXECUTION_QUOTA_LEASE_TTL_SECONDS",
                default="300",
                minimum=1,
                maximum=3_600,
            ),
        ),
        audit_reader=lambda principal, limit: ledger.events_for(
            principal, limit=limit
        ),
        memory_reader=lambda principal, limit: tuple(
            record
            for record in memory_store.retrieve(
                principal, scope_id=principal.org_id, limit=limit
            )
            if record.classification
            in {MemoryClassification.PUBLIC, MemoryClassification.INTERNAL}
        ),
    )
    return AsgiGovernedReadApplication(
        control,
        auth,
        approvals=approvals,
        readiness_check=lambda: (
            control_store.check_ready()
            and convergence.check_ready()
            and opa.check_ready()
            and session_auth.sessions.check_ready()
            and runtime.ready()
        ),
        shutdown_callback=_shutdown_services(convergence, runtime),
        metrics=metrics,
        auth_service=session_auth,
        scim=scim,
        mcp=mcp,
        schedules=schedules,
        expert_query=ExpertQueryControl(kernel),
        max_concurrent_requests=bounded_int_setting(
            "ORQESTRA_MAX_CONCURRENT_REQUESTS",
            default="32",
            minimum=1,
            maximum=1_024,
        ),
        max_body_bytes=bounded_int_setting(
            "ORQESTRA_MAX_REQUEST_BYTES",
            default="16384",
            minimum=1,
            maximum=10_000_000,
        ),
        max_goal_chars=bounded_int_setting(
            "ORQESTRA_MAX_GOAL_CHARS",
            default="2000",
            minimum=1,
            maximum=100_000,
        ),
        metrics_enabled=_boolean_setting("ORQESTRA_METRICS_ENABLED"),
    )


def _tenant_bindings() -> dict[tuple[str, str], TenantBinding]:
    from control_api.settings import load_json_object

    raw = _read_setting("ORQESTRA_TENANT_DATABASES")
    if not raw:
        raise ValueError("ORQESTRA_TENANT_DATABASES or ORQESTRA_TENANT_DATABASES_FILE is required.")
    data = load_json_object(raw, label="Tenant database configuration")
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


def _schedule_roles() -> frozenset[str]:
    roles = frozenset(
        role.strip().lower()
        for role in _read_setting("ORQESTRA_SCHEDULE_ROLES").split(",")
        if role.strip()
    )
    return roles or frozenset({"admin"})


def _shutdown_services(convergence: TenantBindingConvergence, runtime: TemporalRuntime):
    def shutdown() -> None:
        convergence.close()
        runtime.close()

    return shutdown


def _boolean_setting(name: str) -> bool:
    value = _read_setting(name).lower() or "false"
    if value not in {"true", "false", "1", "0"}:
        raise ValueError(f"{name} must be a boolean.")
    return value in {"true", "1"}


def _mcp_endpoint(
    kernel: ExecutionKernel,
    control_store: PostgresControlPlaneStore,
    audit_sink: GovernanceAuditSink,
) -> McpHttpEndpoint | None:
    if not _boolean_setting("ORQESTRA_MCP_ENABLED"):
        return None
    secret = _required_setting("ORQESTRA_DELEGATION_SECRET").encode("utf-8")
    verifier = DelegationTokenVerifier(
        secret, PostgresAgentRegistry(control_store)
    )
    server = McpGovernedReadServer(
        verifier=verifier,
        execute=lambda principal, delegation, database_id, plan: kernel.execute(
            principal=principal,
            database_id=database_id,
            plan=plan,
            task_id=delegation.task_id,
            delegation=delegation,
        ),
        audit_sink=lambda event: persist_kernel_audit(audit_sink, event),
    )
    return McpHttpEndpoint(server, verifier)


def _immutable_audit_sink(metrics: RequestMetrics | None = None):
    if not is_production_environment():
        return None
    sink = S3ObjectLockAuditSink.from_environment(
        bucket=_required_setting("ORQESTRA_AUDIT_WORM_BUCKET"),
        prefix=_required_setting("ORQESTRA_AUDIT_WORM_PREFIX", default="orqestra-audit"),
        endpoint_url=_read_setting("ORQESTRA_AUDIT_WORM_ENDPOINT") or None,
        region_name=_required_setting("ORQESTRA_AUDIT_WORM_REGION", default="us-east-1"),
        retention_days=int(
            _required_setting("ORQESTRA_AUDIT_WORM_RETENTION_DAYS", default="2555")
        ),
    )
    if metrics is None:
        return sink
    return ObservedAuditSink(sink, on_failure=metrics.record_audit_delivery_failure)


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
