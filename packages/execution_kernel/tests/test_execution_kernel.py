from __future__ import annotations

import pytest

from approval_plane import (
    ApprovalDecision,
    ApprovalRequest,
    ApprovalStatus,
)
from execution_kernel import (
    CancellationToken,
    CapabilityRegistry,
    CapabilitySpec,
    DelegationContext,
    ExecutionCancelled,
    ExecutionKernel,
    ExecutionLimits,
    ExecutionTimedOut,
    Principal,
    QueryPlan,
    TenantBinding,
    TenantBindingRegistry,
    TenantResolutionError,
    SqlValidationError,
    set_tenant_context,
    validate_read_query,
)
from tests.policy_fixtures import StaticPolicyEvaluator
from datetime import datetime, timedelta, timezone
from uuid import uuid4


# Explicit test fixture (Wave 3-C): kernel approval-gating tests drive the
# kernel through this double. Approval authority semantics themselves are
# covered against PostgreSQL in approval_plane's live tests.
class _FakeApprovalChecker:
    def __init__(self) -> None:
        self._requests: dict[str, ApprovalRequest] = {}

    def create(self, requester, *, task_id, capability, reason, expires_at):
        request = ApprovalRequest(
            approval_id=str(uuid4()),
            org_id=requester.org_id,
            task_id=task_id,
            capability=capability,
            requester_id=requester.user_id,
            reason=reason,
            expires_at=expires_at,
        )
        self._requests[request.approval_id] = request
        return request

    def decide(self, approver, approval_id, decision, *, expected_version):
        request = self._requests[approval_id]
        assert request.version == expected_version
        status = (
            ApprovalStatus.APPROVED
            if decision is ApprovalDecision.APPROVE
            else ApprovalStatus.REJECTED
        )
        updated = request.decided(status, approver.user_id)
        self._requests[approval_id] = updated
        return updated

    def is_approved(self, principal, approval_id, *, task_id, capability):
        request = self._requests.get(approval_id)
        return (
            request is not None
            and request.org_id == principal.org_id
            and request.task_id == task_id
            and request.capability == capability
            and request.is_active()
        )


class FakeExecutor:
    def __init__(self) -> None:
        self.calls = []

    def execute(self, binding, query, params):
        self.calls.append((binding, query, params))
        return [
            {"id": 1, "email": "one@example.test"},
            {"id": 2, "email": "two@example.test"},
            {"id": 3, "email": "three@example.test"},
        ]


class CancellableExecutor(FakeExecutor):
    def __init__(self, outcome=None) -> None:
        super().__init__()
        self.outcome = outcome

    def execute_with_context(self, binding, query, params, context):
        self.calls.append((binding, query, params))
        context.ensure_active()
        if self.outcome is not None:
            raise self.outcome
        return [{"id": 1}]


def make_principal() -> Principal:
    return Principal(
        user_id="user-1",
        org_id="org-1",
        roles=frozenset({"viewer"}),
    )


def test_tenant_binding_rejects_inline_credentials_and_enforces_egress():
    with pytest.raises(ValueError, match="must not contain credentials"):
        TenantBinding("org-1", "analytics", "postgres", "postgresql://user:pass@db")

    binding = TenantBinding(
        "org-1",
        "analytics",
        "postgres",
        "postgresql://db.example.test:5432/analytics",
        secret_ref="connectors/org-1/analytics",
        allowed_hosts=frozenset({"db.example.test"}),
        allowed_ports=frozenset({5432}),
    )

    assert binding.allows_target()


def test_tenant_binding_rejects_target_outside_egress_policy():
    with pytest.raises(ValueError, match="egress policy"):
        TenantBinding(
            "org-1",
            "analytics",
            "postgres",
            "postgresql://other.example.test:5432/analytics",
            secret_ref="connectors/org-1/analytics",
            allowed_hosts=frozenset({"db.example.test"}),
            allowed_ports=frozenset({5432}),
        )


def test_set_tenant_context_sets_scope_once_and_rejects_blank_org():
    class RecordingConnection:
        def __init__(self) -> None:
            self.calls = []

        def execute(self, sql, params=None):
            self.calls.append((sql, params))

    connection = RecordingConnection()
    set_tenant_context(connection, "org-1")
    assert connection.calls == [
        ("SELECT set_config('app.org_id', %s, true)", ("org-1",))
    ]

    with pytest.raises(ValueError, match="org_id"):
        set_tenant_context(connection, "   ")
    with pytest.raises(ValueError, match="org_id"):
        set_tenant_context(connection, None)
    assert len(connection.calls) == 1


def test_tenant_binding_registry_replaces_bindings_atomically():
    first = TenantBinding(
        org_id="org-1",
        database_id="analytics",
        connector_id="connector-1",
        target="target-1",
    )
    second = TenantBinding(
        org_id="org-2",
        database_id="analytics",
        connector_id="connector-2",
        target="target-2",
    )
    registry = TenantBindingRegistry({("org-1", "analytics"): first})

    assert registry.version == 1
    assert registry.resolve(Principal("user-1", "org-1"), "analytics") is first
    assert registry.replace({("org-2", "analytics"): second}) == 2
    with pytest.raises(TenantResolutionError):
        registry.resolve(Principal("user-1", "org-1"), "analytics")
    assert registry.resolve(Principal("user-2", "org-2"), "analytics") is second


def test_tenant_binding_registry_rejects_empty_or_mismatched_replacements():
    registry = TenantBindingRegistry(
        {
            ("org-1", "analytics"): TenantBinding(
                org_id="org-1",
                database_id="analytics",
                connector_id="connector-1",
                target="target-1",
            )
        }
    )
    with pytest.raises(ValueError, match="must not be empty"):
        registry.replace({})
    with pytest.raises(ValueError, match="does not match"):
        registry.replace(
            {
                ("org-2", "analytics"): TenantBinding(
                    org_id="org-1",
                    database_id="analytics",
                    connector_id="connector-1",
                    target="target-1",
                )
            }
        )


def make_kernel(audit_events, executor=None):
    executor = executor or FakeExecutor()
    tenants = TenantBindingRegistry(
        {
            ("org-1", "analytics"): TenantBinding(
                org_id="org-1",
                database_id="analytics",
                connector_id="postgres-primary",
                target="server-owned-target",
            )
        }
    )
    policy = StaticPolicyEvaluator(
        allow_rules=(
            {
                "capability": "data.execute_read_query",
                "org_id": "org-1",
                "roles": ("viewer",),
                "database_id": "analytics",
                "tables": ("customers",),
                "masked_columns": ("email",),
            },
        )
    )
    return (
        ExecutionKernel(
            tenants=tenants,
            policy=policy,
            executor=executor,
            audit_sink=audit_events.append,
            limits=ExecutionLimits(max_rows=2),
        ),
        executor,
    )


def make_approval_kernel(audit_events, approval_checker=None):
    executor = FakeExecutor()
    tenants = TenantBindingRegistry(
        {
            ("org-1", "analytics"): TenantBinding(
                org_id="org-1",
                database_id="analytics",
                connector_id="postgres-primary",
                target="server-owned-target",
            )
        }
    )
    policy = StaticPolicyEvaluator(
        allow_rules=(
            {
                "capability": "data.execute_read_query",
                "org_id": "org-1",
                "roles": ("viewer",),
                "database_id": "analytics",
                "tables": ("customers",),
            },
        )
    )
    kernel = ExecutionKernel(
        tenants=tenants,
        policy=policy,
        executor=executor,
        audit_sink=audit_events.append,
        capabilities=CapabilityRegistry(
            (
                CapabilitySpec(
                    name="data.execute_read_query",
                    description="Read data",
                    read_only=True,
                    requires_approval=True,
                ),
            )
        ),
        approval_checker=approval_checker,
    )
    return kernel, executor


def test_kernel_resolves_tenant_authorizes_masks_and_bounds_results():
    events = []
    kernel, executor = make_kernel(events)

    result = kernel.execute(
        principal=make_principal(),
        database_id="analytics",
        plan=QueryPlan("SELECT id, email FROM customers"),
        task_id="task-1",
    )

    assert result.rows == ({"id": 1, "email": None}, {"id": 2, "email": None})
    assert result.truncated is True
    assert result.result_bytes > 0
    assert executor.calls[0][0].target == "server-owned-target"
    assert [event.event_type for event in events] == [
        "capability_decision",
        "capability_executed",
    ]


def test_kernel_denies_unmatched_policy_before_executor():
    events = []
    kernel, executor = make_kernel(events)

    with pytest.raises(PermissionError, match="No allow policy"):
        kernel.execute(
            principal=make_principal(),
            database_id="analytics",
            plan=QueryPlan("SELECT id FROM secrets"),
        )

    assert executor.calls == []
    assert events[0].decision == "deny"


def test_delegation_scopes_agent_to_registered_capability_and_task():
    events = []
    kernel, executor = make_kernel(events)
    delegation = DelegationContext(
        agent_id="analyst-agent",
        task_id="task-42",
        allowed_capabilities=frozenset({"data.execute_read_query"}),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )

    result = kernel.execute(
        principal=make_principal(),
        database_id="analytics",
        plan=QueryPlan("SELECT id FROM customers"),
        delegation=delegation,
    )

    assert result.rows
    assert events[0].agent_id == "analyst-agent"
    assert events[0].task_id == "task-42"


def test_expired_delegation_cannot_execute():
    events = []
    kernel, executor = make_kernel(events)
    delegation = DelegationContext(
        agent_id="analyst-agent",
        task_id="task-42",
        allowed_capabilities=frozenset({"data.execute_read_query"}),
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )

    with pytest.raises(PermissionError, match="does not authorize"):
        kernel.execute(
            principal=make_principal(),
            database_id="analytics",
            plan=QueryPlan("SELECT id FROM customers"),
            delegation=delegation,
        )

    assert executor.calls == []


def test_approval_required_capability_validates_approval_before_execution():
    events = []
    approvals = _FakeApprovalChecker()
    kernel, executor = make_approval_kernel(events, approvals)
    request = approvals.create(
        make_principal(),
        task_id="task-42",
        capability="data.execute_read_query",
        reason="Export analysis.",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    approvals.decide(
        Principal(user_id="approver", org_id="org-1"),
        request.approval_id,
        ApprovalDecision.APPROVE,
        expected_version=request.version,
    )
    delegation = DelegationContext(
        agent_id="analyst-agent",
        task_id="task-42",
        allowed_capabilities=frozenset({"data.execute_read_query"}),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        approval_id=request.approval_id,
    )

    result = kernel.execute(
        principal=make_principal(),
        database_id="analytics",
        plan=QueryPlan("SELECT id FROM customers"),
        delegation=delegation,
    )

    assert result.rows
    assert executor.calls


def test_approval_required_capability_fails_closed_without_checker():
    events = []
    approvals = _FakeApprovalChecker()
    kernel, executor = make_approval_kernel(events)
    request = approvals.create(
        make_principal(),
        task_id="task-42",
        capability="data.execute_read_query",
        reason="Export analysis.",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    delegation = DelegationContext(
        agent_id="analyst-agent",
        task_id="task-42",
        allowed_capabilities=frozenset({"data.execute_read_query"}),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        approval_id=request.approval_id,
    )

    with pytest.raises(PermissionError, match="cannot be validated"):
        kernel.execute(
            principal=make_principal(),
            database_id="analytics",
            plan=QueryPlan("SELECT id FROM customers"),
            delegation=delegation,
        )

    assert executor.calls == []
    assert events[-1].decision == "deny"


def test_delegation_rejects_conflicting_task_id():
    events = []
    kernel, executor = make_kernel(events)
    delegation = DelegationContext(
        agent_id="analyst-agent",
        task_id="task-42",
        allowed_capabilities=frozenset({"data.execute_read_query"}),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )

    with pytest.raises(PermissionError, match="does not match"):
        kernel.execute(
            principal=make_principal(),
            database_id="analytics",
            plan=QueryPlan("SELECT id FROM customers"),
            task_id="different-task",
            delegation=delegation,
        )

    assert executor.calls == []
    assert events[-1].decision == "deny"


def test_cancelled_execution_is_rejected_before_connector_call():
    events = []
    executor = CancellableExecutor()
    kernel, executor = make_kernel(events, executor)
    cancellation = CancellationToken()
    cancellation.cancel()

    with pytest.raises(ExecutionCancelled, match="cancelled"):
        kernel.execute(
            principal=make_principal(),
            database_id="analytics",
            plan=QueryPlan("SELECT id FROM customers"),
            cancellation=cancellation,
        )

    assert executor.calls == []
    assert events[-1].event_type == "capability_execution"
    assert events[-1].decision == "deny"


def test_cancellable_executor_receives_deadline():
    events = []
    executor = CancellableExecutor(outcome=ExecutionTimedOut("connector timeout"))
    kernel = ExecutionKernel(
        tenants=TenantBindingRegistry(
            {
                ("org-1", "analytics"): TenantBinding(
                    org_id="org-1",
                    database_id="analytics",
                    connector_id="postgres-primary",
                    target="server-owned-target",
                )
            }
        ),
        policy=StaticPolicyEvaluator(
            allow_rules=(
                {
                    "capability": "data.execute_read_query",
                    "org_id": "org-1",
                    "roles": ("viewer",),
                    "database_id": "analytics",
                    "tables": ("customers",),
                },
            )
        ),
        executor=executor,
        audit_sink=events.append,
        limits=ExecutionLimits(timeout_seconds=0.1),
    )

    with pytest.raises(ExecutionTimedOut, match="connector timeout"):
        kernel.execute(
            principal=make_principal(),
            database_id="analytics",
            plan=QueryPlan("SELECT id FROM customers"),
        )

    assert executor.calls
    assert events[-1].event_type == "capability_execution"
    assert events[-1].decision == "deny"


@pytest.mark.parametrize(
    "task_id, approval_id, expected_message",
    [
        ("task-42", None, "approval is required"),
        ("wrong-task", "approved", "invalid, expired, or out of scope"),
    ],
)
def test_approval_required_capability_denies_missing_or_mismatched_approval(
    task_id, approval_id, expected_message
):
    events = []
    approvals = _FakeApprovalChecker()
    kernel, executor = make_approval_kernel(events, approvals)
    if approval_id == "approved":
        request = approvals.create(
            make_principal(),
            task_id="task-42",
            capability="data.execute_read_query",
            reason="Export analysis.",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        approvals.decide(
            Principal(user_id="approver", org_id="org-1"),
            request.approval_id,
            ApprovalDecision.APPROVE,
            expected_version=request.version,
        )
        approval_id = request.approval_id
    delegation = DelegationContext(
        agent_id="analyst-agent",
        task_id=task_id,
        allowed_capabilities=frozenset({"data.execute_read_query"}),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        approval_id=approval_id,
    )

    with pytest.raises(PermissionError, match=expected_message):
        kernel.execute(
            principal=make_principal(),
            database_id="analytics",
            plan=QueryPlan("SELECT id FROM customers"),
            delegation=delegation,
        )

    assert executor.calls == []
    assert events[-1].decision == "deny"


def test_registry_rejects_duplicate_capabilities():
    registry = CapabilityRegistry()
    capability = CapabilitySpec(
        name="data.execute_read_query",
        description="Read data",
        read_only=True,
    )
    registry.register(capability)

    with pytest.raises(PermissionError, match="already registered"):
        registry.register(capability)


def test_kernel_rejects_cross_tenant_database_resolution():
    events = []
    kernel, executor = make_kernel(events)
    other_tenant = Principal(user_id="user-2", org_id="org-2", roles=frozenset({"viewer"}))

    with pytest.raises(PermissionError, match="not available"):
        kernel.execute(
            principal=other_tenant,
            database_id="analytics",
            plan=QueryPlan("SELECT id FROM customers"),
        )

    assert executor.calls == []
    assert events[0].decision == "deny"


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE customers SET email = 'x'",
        "SELECT pg_sleep(10) FROM customers",
        "SELECT * FROM information_schema.tables",
        "SELECT id FROM customers; SELECT id FROM orders",
        "SELECT id FROM customers -- comment",
        "SELECT SLEEP(10) FROM customers",
        "SELECT BENCHMARK(1000000, MD5('x')) FROM customers",
        "SELECT LOAD_FILE('/etc/passwd') FROM customers",
        "SELECT GET_LOCK('x', 10) FROM customers",
        "SELECT * FROM mysql.user",
        "SELECT * FROM performance_schema.threads",
        "SELECT id INTO OUTFILE '/tmp/export' FROM customers",
    ],
)
def test_read_validator_rejects_unsafe_queries(sql):
    with pytest.raises(SqlValidationError):
        validate_read_query(sql)


def test_read_validator_rejects_mysql_select_into_outfile():
    with pytest.raises(SqlValidationError):
        validate_read_query(
            "SELECT id INTO OUTFILE '/tmp/export' FROM customers", dialect="mysql"
        )


def test_read_validator_accepts_mysql_backtick_select():
    validated = validate_read_query("SELECT `id` FROM `customers`", dialect="mysql")

    assert validated.tables == ("customers",)
    assert validated.columns == frozenset({"id"})


def test_read_validator_accepts_parameterized_postgres_select():
    validated = validate_read_query(
        'SELECT "track"."title" FROM "track" '
        'WHERE "track"."title" LIKE %(title)s LIMIT 100'
    )

    assert validated.tables == ("track",)
    assert validated.columns == frozenset({"title"})


def test_read_validator_rejects_positional_postgres_parameters():
    with pytest.raises(SqlValidationError, match="named PostgreSQL"):
        validate_read_query('SELECT "title" FROM "track" WHERE "title" LIKE %s')
