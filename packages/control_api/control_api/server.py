"""Production application factory for the governed read control service."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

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
from control_api.session_auth import SessionPrincipalResolver, SessionSecurityConfiguration
from control_api.session_store import OpaqueSessionStore
from connector_execution import Boto3SecretsManagerResolver, SecretReference, SecretResolver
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
    PostgresLeaseStore,
    PostgresTaskRepository,
    PostgresWorkflowReportStore,
)
from memory_service import (
    OllamaEmbeddingProvider,
    OpenAIEmbeddingProvider,
    PostgresMemoryStore,
)
from read_workflows import (
    AllowlistedPlanProvider,
    ContextAssembler,
    ContextPolicy,
    HttpTypedPlanGenerator,
    KernelCapabilityExecutor,
    KernelReadRequest,
    ModelReadWorkflowPlanner,
    ReferenceTypedPlanGenerator,
)
from semantic_catalog import PostgresSemanticCatalog


class _PostgresQueryExecutor:
    """Synchronous read-only PostgreSQL executor used behind ASGI worker threads."""

    def __init__(self, secret_resolver: SecretResolver) -> None:
        self._secret_resolver = secret_resolver

    def execute(self, binding, query, params):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("psycopg is required for PostgreSQL execution.") from exc

        if binding.secret_ref is None:
            raise RuntimeError("Tenant database binding has no secret reference.")
        if not binding.allows_target():
            raise PermissionError("Tenant database target is not allowlisted for egress.")
        credentials = asyncio.run(
            self._secret_resolver.resolve(SecretReference(binding.secret_ref))
        )
        allowed_credentials = {
            "dbname",
            "host",
            "port",
            "user",
            "password",
            "sslmode",
            "sslrootcert",
            "sslcert",
            "sslkey",
        }
        if any(key not in allowed_credentials for key in credentials):
            raise ValueError("Connector secret contains an unsupported field.")
        if any(not isinstance(value, str) or not value for value in credentials.values()):
            raise ValueError("Connector secret values must be non-empty strings.")
        with psycopg.connect(
            binding.target,
            connect_timeout=float(os.getenv("ORQESTRA_DB_CONNECT_TIMEOUT", "5")),
            row_factory=dict_row,
            **dict(credentials),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('app.org_id', %s, true)",
                    (binding.org_id,),
                )
                cursor.execute("SET TRANSACTION READ ONLY")
                timeout_ms = int(float(os.getenv("ORQESTRA_DB_TIMEOUT", "30")) * 1000)
                cursor.execute(f"SET LOCAL statement_timeout = '{timeout_ms}ms'")
                cursor.execute(query.sql, params)
                return tuple(cursor.fetchmany(5001))


class _ServerOwnedQueryBuilder:
    def __init__(self, database_id: str) -> None:
        self._database_id = database_id

    def build(self, principal: Principal, step) -> KernelReadRequest:
        del principal
        return KernelReadRequest(
            database_id=self._database_id,
            plan=QueryPlan("SELECT 1 AS governed_read"),
        )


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
    embedding_provider = _embedding_provider()
    control_store = PostgresControlPlaneStore(control_database_dsn)
    audit_sink = GovernanceAuditSink(control_store, _immutable_audit_sink())
    control_store.set_event_sink(audit_sink.append)
    opa = OpaPolicyService.from_environment()
    policy = OpaPolicyEvaluator(
        opa,
        timeout_seconds=float(_required_setting("ORQESTRA_OPA_TIMEOUT", default="1.0")),
    )
    secret_resolver = Boto3SecretsManagerResolver()
    kernel = ExecutionKernel(
        tenants=TenantBindingRegistry(tenant_bindings),
        policy=policy,
        executor=_PostgresQueryExecutor(secret_resolver),
        audit_sink=lambda event: persist_kernel_audit(audit_sink, event),
    )
    capability_executor = KernelCapabilityExecutor(
        kernel,
        {
            "catalog.search_semantic_metadata": _ServerOwnedQueryBuilder(database_id),
            "data.plan_read_query": _ServerOwnedQueryBuilder(database_id),
        },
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
        generators = {"reference-v1": ReferenceTypedPlanGenerator()}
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
    service = GovernedReadWorkflowService(
        orchestrator,
        ModelReadWorkflowPlanner(
            AllowlistedPlanProvider(
                provider=provider_name,
                model=model,
                prompt_version=_required_setting(
                    "ORQESTRA_PROMPT_VERSION", default="goal-context-v1"
                ),
                generators=generators,
                allowed_capabilities=allowed_capabilities,
            )
        ),
    )
    control = GovernedReadControl(
        service,
        _CatalogContextProvider(control_database_dsn, embedding_provider),
    )
    return AsgiGovernedReadApplication(
        control,
        auth,
        readiness_check=lambda: (
            bool(tenant_bindings)
            and control_store.check_ready()
            and opa.check_ready()
            and session_auth.sessions.check_ready()
        ),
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


def _required_setting(name: str, *, default: str | None = None) -> str:
    value = _read_setting(name)
    if value:
        return value
    if default is not None:
        return default
    raise ValueError(f"{name} is required.")


def _read_setting(name: str) -> str:
    value = os.getenv(name)
    if value is not None and value.strip():
        return value.strip()
    file_name = os.getenv(f"{name}_FILE")
    if file_name:
        return Path(file_name).read_text(encoding="utf-8").strip()
    return ""


def _immutable_audit_sink():
    if _read_setting("ORQESTRA_ENVIRONMENT").lower() not in {"prod", "production"}:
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


def _embedding_provider():
    provider = _required_setting("ORQESTRA_EMBEDDING_PROVIDER", default="none")
    if provider == "none":
        return None
    if provider == "ollama":
        return OllamaEmbeddingProvider(
            endpoint=_required_setting(
                "ORQESTRA_EMBEDDING_ENDPOINT",
                default="http://localhost:11434/v1/embeddings",
            ),
            model=_required_setting(
                "ORQESTRA_EMBEDDING_MODEL",
                default="qwen3-embedding:4b",
            ),
            timeout_seconds=float(
                _required_setting("ORQESTRA_EMBEDDING_TIMEOUT", default="30")
            ),
            max_input_chars=int(
                _required_setting("ORQESTRA_EMBEDDING_MAX_INPUT_CHARS", default="12000")
            ),
        )
    if provider != "openai":
        raise ValueError("ORQESTRA_EMBEDDING_PROVIDER is not allowlisted.")
    return OpenAIEmbeddingProvider(
        _required_setting("ORQESTRA_EMBEDDING_API_KEY"),
        endpoint=_required_setting(
            "ORQESTRA_EMBEDDING_ENDPOINT",
            default="https://api.openai.com/v1/embeddings",
        ),
        timeout_seconds=float(
            _required_setting("ORQESTRA_EMBEDDING_TIMEOUT", default="10")
        ),
        max_input_chars=int(
            _required_setting("ORQESTRA_EMBEDDING_MAX_INPUT_CHARS", default="12000")
        ),
    )


app = create_application()
