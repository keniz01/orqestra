from __future__ import annotations

import pytest

from control_api.expert_sql import ExpertQueryControl, ExpertQueryRequest
from execution_kernel import (
    ExecutionKernel,
    Principal,
    TenantBinding,
    TenantBindingRegistry,
)
from tests.policy_fixtures import StaticPolicyEvaluator


class RecordingExecutor:
    def __init__(self) -> None:
        self.calls = []

    def execute(self, binding, query, params):
        self.calls.append((binding.database_id, query.sql, params))
        return [{"id": 1, "secret": "masked"}, {"id": 2, "secret": "masked"}]


def make_kernel(executor, policy=None) -> ExecutionKernel:
    return ExecutionKernel(
        tenants=TenantBindingRegistry(
            {
                ("org-1", "analytics"): TenantBinding(
                    "org-1",
                    "analytics",
                    "postgres",
                    "postgresql://db.example.test:5432/analytics",
                    secret_ref="connectors/org-1/analytics",
                    allowed_hosts=frozenset({"db.example.test"}),
                    allowed_ports=frozenset({5432}),
                )
            }
        ),
        policy=policy
        or StaticPolicyEvaluator(
            allow_rules=(
                {"capability": "data.execute_read_query", "tables": {"orders"}},
            )
        ),
        executor=executor,
        audit_sink=lambda event: None,
    )


def principal() -> Principal:
    return Principal("user-1", "org-1", frozenset({"viewer"}))


def test_expert_query_executes_through_kernel_and_returns_bounded_rows():
    executor = RecordingExecutor()
    control = ExpertQueryControl(make_kernel(executor))

    response = control.execute(
        principal(),
        ExpertQueryRequest(
            "analytics", "SELECT id, secret FROM orders WHERE id = %(limit)s", {"limit": 2}
        ),
    )

    assert response.rows == (
        {"id": 1, "secret": "masked"},
        {"id": 2, "secret": "masked"},
    )
    assert response.truncated is False
    assert len(response.query_hash) == 64
    assert executor.calls == [
        (
            "analytics",
            "SELECT id, secret FROM orders WHERE id = %(limit)s",
            {"limit": 2},
        )
    ]


def test_expert_query_rejects_mutation_and_cross_tenant_access():
    executor = RecordingExecutor()
    control = ExpertQueryControl(make_kernel(executor))

    with pytest.raises(ValueError):
        control.execute(
            principal(), ExpertQueryRequest("analytics", "DELETE FROM orders")
        )
    with pytest.raises(PermissionError):
        control.execute(
            principal(), ExpertQueryRequest("other-db", "SELECT id FROM orders")
        )

    assert executor.calls == []


def test_expert_query_rejects_policy_denied_statement():
    executor = RecordingExecutor()
    control = ExpertQueryControl(
        make_kernel(executor, policy=StaticPolicyEvaluator())
    )

    with pytest.raises(PermissionError):
        control.execute(
            principal(), ExpertQueryRequest("analytics", "SELECT id FROM orders")
        )

    assert executor.calls == []


def test_expert_query_rejects_oversized_input():
    control = ExpertQueryControl(
        make_kernel(RecordingExecutor()), max_sql_chars=5, max_params=1
    )

    with pytest.raises(ValueError):
        control.execute(
            principal(), ExpertQueryRequest("analytics", "SELECT id FROM orders")
        )
    with pytest.raises(ValueError):
        control.execute(
            principal(),
            ExpertQueryRequest("analytics", "SELECT 1", {"a": 1, "b": 2}),
        )
