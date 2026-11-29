import pytest

from scripts.mock_llm import build_plan


def test_mock_provider_returns_a_plan_using_an_allowed_capability():
    assert build_plan(
        {
            "goal": "read revenue",
            "allowed_capabilities": ["data.plan_read_query"],
        }
    ) == {
        "goal": "read revenue",
        "steps": [
            {
                "step_id": "mock-step-1",
                "capability": "data.plan_read_query",
                "arguments": {},
            }
        ],
    }


def test_mock_provider_rejects_missing_goal_or_capabilities():
    with pytest.raises(ValueError):
        build_plan({"allowed_capabilities": ["data.plan_read_query"]})
    with pytest.raises(ValueError):
        build_plan({"goal": "read revenue", "allowed_capabilities": []})
