from __future__ import annotations

import time
from datetime import datetime, timezone

from execution_kernel import (
    CapabilityRequest,
    DecisionProvenance,
    PolicyDecisionResponse,
    OpaPolicyEvaluator,
    Principal,
)


def make_request(org_id: str = "org-1") -> CapabilityRequest:
    return CapabilityRequest(
        principal=Principal("user-1", org_id, frozenset({"viewer"})),
        capability="data.execute_read_query",
        database_id="analytics",
        connector_id="warehouse-1",
        tables=("customers",),
        columns=frozenset({"id", "email"}),
    )


def provenance(tenant_id: str = "org-1") -> DecisionProvenance:
    return DecisionProvenance(
        source="test-policy",
        policy_version="test-v1",
        decision_id="decision-1",
        evaluated_at=datetime.now(timezone.utc),
        tenant_id=tenant_id,
    )


def test_adapter_fails_closed_on_timeout():
    class SlowService:
        def decide(self, request):
            time.sleep(0.2)
            return PolicyDecisionResponse(True, "allowed", provenance())

    adapter = OpaPolicyEvaluator(SlowService(), timeout_seconds=0.01)

    decision = adapter.evaluate(make_request())

    assert decision.allowed is False
    assert "timeout" in decision.reason


def test_adapter_fails_closed_when_service_is_unavailable():
    class UnavailableService:
        def decide(self, request):
            raise ConnectionError("service is down")

    decision = OpaPolicyEvaluator(UnavailableService()).evaluate(make_request())

    assert decision.allowed is False
    assert decision.reason == "OPA unavailable."


def test_adapter_fails_closed_on_malformed_response():
    class MalformedService:
        def decide(self, request):
            return {"allowed": True, "reason": "allowed"}

    decision = OpaPolicyEvaluator(MalformedService()).evaluate(make_request())

    assert decision.allowed is False
    assert "malformed" in decision.reason


def test_adapter_fails_closed_on_tenant_mismatch():
    class WrongTenantService:
        def decide(self, request):
            return PolicyDecisionResponse(
                True,
                "allowed",
                provenance(tenant_id="org-other"),
            )

    decision = OpaPolicyEvaluator(WrongTenantService()).evaluate(make_request())

    assert decision.allowed is False
    assert "tenant mismatch" in decision.reason


def test_adapter_records_each_decision_including_failures():
    class AllowingService:
        def decide(self, request):
            return PolicyDecisionResponse(True, "allowed", provenance())

    class FailingService:
        def decide(self, request):
            raise ConnectionError("service is down")

    decisions: list[bool] = []

    OpaPolicyEvaluator(
        AllowingService(), decision_recorder=decisions.append
    ).evaluate(make_request())
    OpaPolicyEvaluator(
        FailingService(), decision_recorder=decisions.append
    ).evaluate(make_request())

    assert decisions == [True, False]
