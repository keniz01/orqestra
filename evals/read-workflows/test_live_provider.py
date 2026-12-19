"""Opt-in tier: smoke the real configured model provider.

Skipped unless ``ORQESTRA_MODEL_ENDPOINT`` is set. Assertions stay loose
because real model output is nondeterministic: the plan must be structurally
valid, echo the goal, and stay inside the capability allowlist.
"""

from __future__ import annotations

import os

import pytest

from execution_kernel import Principal
from read_workflows import GovernedContext, HttpTypedPlanGenerator

pytestmark = pytest.mark.live

CAPABILITY = "catalog.metric"
GOAL = "compare monthly revenue"


def test_live_provider_returns_a_governed_plan() -> None:
    endpoint = os.environ.get("ORQESTRA_MODEL_ENDPOINT", "")
    if not endpoint:
        pytest.skip("ORQESTRA_MODEL_ENDPOINT is not set")
    generator = HttpTypedPlanGenerator(
        endpoint=endpoint,
        model=os.environ.get("ORQESTRA_MODEL", "eval-model"),
        prompt_version="eval-v1",
        allowed_capabilities=frozenset({CAPABILITY}),
        api_key=os.environ.get("ORQESTRA_MODEL_API_KEY") or None,
    )

    plan = generator.generate(
        Principal(user_id="eval-user", org_id="eval-org"),
        GOAL,
        GovernedContext("eval-org"),
    )

    assert plan.goal == GOAL
    assert plan.steps
    assert all(step.capability == CAPABILITY for step in plan.steps)
