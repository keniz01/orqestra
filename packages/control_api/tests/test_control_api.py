from __future__ import annotations

import threading
from dataclasses import dataclass

import pytest
from control_api import (
    GoalRequest,
    GovernedReadControl,
    RedisTenantExecutionQuota,
    TenantExecutionQuota,
    TenantExecutionQuotaExceeded,
)
from execution_kernel import Principal
from memory_service import (
    MemoryClassification,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    RetentionClass,
)
from read_workflows import GovernedContext, ReadWorkflowReport, WorkflowResultState


class FakeRedisQuota:
    def __init__(self) -> None:
        self.entries: dict[str, dict[str, int]] = {}
        self.now_ms = 1_000
        self.fail = False
        self.malformed = False

    def eval(self, script, numkeys, *args):
        if self.fail:
            raise ConnectionError("redis unavailable")
        key = str(args[0])
        if "ZREMRANGEBYSCORE" in script:
            ttl_ms, capacity, token, _ttl = args[1:]
            entries = self.entries.setdefault(key, {})
            for old_token, old_expiry in list(entries.items()):
                if old_expiry <= self.now_ms:
                    del entries[old_token]
            if len(entries) >= int(capacity):
                return "malformed" if self.malformed else 0
            entries[str(token)] = self.now_ms + int(ttl_ms)
            return "malformed" if self.malformed else 1
        token = str(args[1])
        removed = int(token in self.entries.get(key, {}))
        self.entries.get(key, {}).pop(token, None)
        if not self.entries.get(key):
            self.entries.pop(key, None)
        return removed


def test_redis_quota_acquires_and_releases_a_tenant_lease():
    backend = FakeRedisQuota()
    quota = RedisTenantExecutionQuota(backend, 1, lease_ttl_seconds=10)

    token = quota.acquire("org-1")
    assert token
    with pytest.raises(TenantExecutionQuotaExceeded):
        quota.acquire("org-1")
    quota.release("org-1", token)
    assert quota.acquire("org-1")


def test_redis_quota_isolates_tenants_and_cleans_expired_leases():
    backend = FakeRedisQuota()
    quota = RedisTenantExecutionQuota(backend, 1, lease_ttl_seconds=10)

    first = quota.acquire("org-1")
    assert quota.acquire("org-2")
    backend.now_ms += 11_000
    assert quota.acquire("org-1")
    quota.release("org-1", first)


def test_redis_quota_fails_closed_on_redis_failure_or_malformed_response():
    backend = FakeRedisQuota()
    quota = RedisTenantExecutionQuota(backend, 1)

    backend.fail = True
    with pytest.raises(TenantExecutionQuotaExceeded, match="unavailable"):
        quota.acquire("org-1")

    backend.fail = False
    backend.malformed = True
    with pytest.raises(TenantExecutionQuotaExceeded, match="invalid"):
        quota.acquire("org-1")


@dataclass
class ContextProvider:
    context: GovernedContext
    calls: list[tuple[str, str]]

    def build(self, principal: Principal, goal: str) -> GovernedContext:
        self.calls.append((principal.org_id, goal))
        return self.context


@dataclass
class FakeService:
    report: ReadWorkflowReport

    def run_goal(self, principal, goal, context):
        assert context.tenant_id == principal.org_id
        assert goal == self.report.goal
        return type(
            "Outcome",
            (),
            {"task": type("Task", (), {"task_id": self.report.trace_id})(), "report": self.report},
        )()

    def report_for(self, principal, trace_id):
        return self.report if trace_id == self.report.trace_id else None

    def reports_for(self, principal, *, limit):
        return (self.report,)[:limit]


def test_goal_boundary_assembles_context_and_replays_tenant_scoped_report():
    principal = Principal("user-1", "org-1", frozenset({"viewer"}))
    report = ReadWorkflowReport(
        goal="compare monthly revenue",
        state=WorkflowResultState.COMPLETED,
        values={"amount": 42},
        citations=("warehouse:revenue",),
        query_hashes=("abc123",),
        confidence=0.9,
        trace_id="task-1",
    )
    service = FakeService(report)
    provider = ContextProvider(GovernedContext("org-1", ()), [])
    control = GovernedReadControl(service, provider)

    response = control.submit(principal, GoalRequest(report.goal))

    assert response.trace_id == "task-1"
    assert response.report == report
    assert provider.calls == [("org-1", report.goal)]
    assert control.report_for(principal, "task-1") == report
    assert control.reports_for(principal) == (report,)
    with pytest.raises(ValueError):
        control.submit(principal, GoalRequest("   "))


def test_memory_boundary_hides_confidential_and_restricted_records():
    principal = Principal("user-1", "org-1", frozenset({"viewer"}))
    retention = MemoryRetention(RetentionClass.STANDARD)

    def memory_reader(_principal, _limit):
        return tuple(
            MemoryRecord(
                org_id="org-1",
                scope=MemoryScope.TENANT,
                scope_id="org-1",
                content=classification.value,
                classification=classification,
                retention=retention,
                provenance=MemoryProvenance(
                    source="test",
                    source_id=classification.value,
                    recorded_by="test",
                    reason="test",
                ),
            )
            for classification in MemoryClassification
        )

    service = FakeService(
        ReadWorkflowReport(
            goal="memory",
            state=WorkflowResultState.COMPLETED,
            values={},
            citations=("test",),
            query_hashes=(),
            confidence=1.0,
            trace_id="task-1",
        )
    )
    control = GovernedReadControl(
        service,
        ContextProvider(GovernedContext("org-1", ()), []),
        memory_reader=memory_reader,
    )

    records = control.memory_records(principal)

    assert {record.classification for record in records} == {
        MemoryClassification.PUBLIC,
        MemoryClassification.INTERNAL,
    }


def test_tenant_execution_quota_allows_configured_concurrency():
    quota = TenantExecutionQuota(2)
    entered = threading.Barrier(2)
    both_entered = threading.Event()
    release = threading.Event()
    results: list[str] = []

    def operation() -> str:
        entered.wait(timeout=1)
        if entered.n_waiting == 0:
            both_entered.set()
        release.wait(timeout=1)
        return "done"

    threads = [
        threading.Thread(
            target=lambda: results.append(quota.run("org-1", operation))
        )
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    assert both_entered.wait(timeout=1)
    release.set()
    for thread in threads:
        thread.join(timeout=1)

    assert results == ["done", "done"]


def test_tenant_execution_quota_isolated_between_tenants():
    quota = TenantExecutionQuota(1)
    entered = threading.Event()
    release = threading.Event()

    def blocked_operation() -> None:
        entered.set()
        release.wait(timeout=1)

    first = threading.Thread(target=quota.run, args=("org-1", blocked_operation))
    first.start()
    assert entered.wait(timeout=1)

    assert quota.run("org-2", lambda: "other") == "other"
    release.set()
    first.join(timeout=1)


def test_tenant_execution_quota_rejects_when_tenant_is_at_capacity():
    quota = TenantExecutionQuota(1)
    entered = threading.Event()
    release = threading.Event()

    def blocked_operation() -> None:
        entered.set()
        release.wait(timeout=1)

    first = threading.Thread(target=quota.run, args=("org-1", blocked_operation))
    first.start()
    assert entered.wait(timeout=1)

    with pytest.raises(TenantExecutionQuotaExceeded, match="quota"):
        quota.run("org-1", lambda: None)

    release.set()
    first.join(timeout=1)
