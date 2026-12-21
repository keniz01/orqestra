from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from execution_kernel import (
    AgentIdentity,
    DelegationDenied,
    DelegationTokenError,
    DelegationTokenIssuer,
    DelegationTokenVerifier,
    Principal,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SECRET = b"k" * 32
CAPABILITY = "data.execute_read_query"


class Registry:
    def __init__(self, *agents: AgentIdentity) -> None:
        self._agents = {(agent.org_id, agent.agent_id): agent for agent in agents}

    def get(self, org_id, agent_id):
        return self._agents.get((org_id, agent_id))


def agent(**overrides) -> AgentIdentity:
    values = {
        "agent_id": "agent-1",
        "org_id": "org-1",
        "owner_user_id": "owner-1",
        "allowed_capabilities": frozenset({CAPABILITY, "catalog.metric"}),
    }
    values.update(overrides)
    return AgentIdentity(**values)


def principal() -> Principal:
    return Principal("user-1", "org-1", frozenset({"viewer"}))


def issuer(clock=lambda: NOW) -> DelegationTokenIssuer:
    return DelegationTokenIssuer(SECRET, clock=clock)


def verifier(registry=None, clock=lambda: NOW) -> DelegationTokenVerifier:
    return DelegationTokenVerifier(
        SECRET, registry or Registry(agent()), clock=clock
    )


def token(**overrides) -> str:
    values = {
        "task_id": "task-1",
        "capabilities": (CAPABILITY,),
        "ttl_seconds": 300,
    }
    values.update(overrides)
    return issuer().issue(principal(), agent(), **values)


def test_issued_token_verifies_into_a_bounded_context():
    verified = verifier().verify_with_claims(
        token(), capability=CAPABILITY, org_id="org-1", task_id="task-1"
    )

    assert verified.claims.issuer_user_id == "user-1"
    assert verified.claims.agent_id == "agent-1"
    assert verified.context.allowed_capabilities == frozenset({CAPABILITY})
    assert verified.context.expires_at == NOW + timedelta(seconds=300)


def test_forged_signature_is_rejected():
    value = token()
    payload, signature = value.rsplit(".", 1)
    tampered = payload + "." + ("A" if signature[0] != "A" else "B") + signature[1:]

    with pytest.raises(DelegationTokenError, match="signature"):
        verifier().verify(tampered, capability=CAPABILITY)


def test_expired_token_is_rejected():
    later = NOW + timedelta(seconds=301)

    with pytest.raises(DelegationTokenError, match="expired"):
        verifier(clock=lambda: later).verify(token(), capability=CAPABILITY)


def test_token_for_another_tenant_is_denied():
    with pytest.raises(DelegationDenied, match="another tenant"):
        verifier().verify(token(), capability=CAPABILITY, org_id="org-2")


def test_token_for_another_capability_is_denied():
    with pytest.raises(DelegationDenied, match="capability"):
        verifier().verify(token(), capability="catalog.metric")


def test_token_bound_to_another_task_is_denied():
    with pytest.raises(DelegationDenied, match="task"):
        verifier().verify(token(), capability=CAPABILITY, task_id="task-2")


def test_revoked_agent_is_denied():
    registry = Registry(agent(active=False))

    with pytest.raises(DelegationDenied, match="revoked"):
        verifier(registry).verify(token(), capability=CAPABILITY)


def test_unknown_agent_is_denied():
    with pytest.raises(DelegationDenied, match="not found"):
        verifier(Registry()).verify(token(), capability=CAPABILITY)


def test_token_exceeding_the_current_agent_authority_is_denied():
    registry = Registry(agent(allowed_capabilities=frozenset({CAPABILITY})))
    value = issuer().issue(
        principal(),
        agent(),
        task_id="task-1",
        capabilities=(CAPABILITY, "catalog.metric"),
    )

    with pytest.raises(DelegationDenied, match="exceeds"):
        verifier(registry).verify(value, capability=CAPABILITY)


def test_issuer_cannot_exceed_the_agent_authority():
    with pytest.raises(DelegationDenied, match="exceed"):
        issuer().issue(
            principal(),
            agent(),
            task_id="task-1",
            capabilities=("data.write_query",),
        )


def test_issuer_cannot_delegate_across_tenants():
    with pytest.raises(DelegationDenied, match="another tenant"):
        issuer().issue(
            principal(),
            agent(org_id="org-2"),
            task_id="task-1",
            capabilities=(CAPABILITY,),
        )


def test_issuer_cannot_delegate_for_a_revoked_agent():
    with pytest.raises(DelegationDenied, match="revoked"):
        issuer().issue(
            principal(),
            agent(active=False),
            task_id="task-1",
            capabilities=(CAPABILITY,),
        )


@pytest.mark.parametrize("ttl", [0, 3_601])
def test_ttl_is_bounded(ttl):
    with pytest.raises(ValueError, match="ttl_seconds"):
        token(ttl_seconds=ttl)


@pytest.mark.parametrize(
    "value",
    ["", "not-a-token", "orq1..", "orq2.abc.def", "orq1.abc.def.ghi"],
)
def test_malformed_tokens_are_rejected(value):
    with pytest.raises(DelegationTokenError):
        verifier().verify(value, capability=CAPABILITY)


def test_secret_must_be_long_enough():
    with pytest.raises(ValueError, match="secret"):
        DelegationTokenIssuer(b"short")
