from __future__ import annotations

import json

import pytest
from execution_kernel import Principal
from read_workflows import (
    ChatCompletionsTypedPlanGenerator,
    GovernedContext,
    ModelProviderResponseError,
)


PLAN = json.dumps(
    {
        "goal": "read revenue",
        "steps": [
            {
                "step_id": "read",
                "capability": "catalog.metric",
                "arguments": {"metric": "revenue"},
            }
        ],
    }
)


class _Transport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def send(self, endpoint, headers, body, timeout):
        self.requests.append((endpoint, headers, json.loads(body)))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _chat_response(content: str | None) -> tuple[int, bytes]:
    message = {"role": "assistant"}
    if content is not None:
        message["content"] = content
    return 200, json.dumps({"choices": [{"message": message}]}).encode()


def _generator(transport, **kwargs):
    return ChatCompletionsTypedPlanGenerator(
        endpoint="http://localhost:11434/v1/chat/completions",
        model="chat-v1",
        prompt_version="prompt-v1",
        allowed_capabilities=frozenset({"catalog.metric"}),
        transport=transport,
        **kwargs,
    )


def _generate(generator):
    return generator.generate(
        Principal(user_id="user-1", org_id="org-1"),
        "read revenue",
        GovernedContext("org-1"),
    )


def test_chat_generator_returns_a_typed_plan_from_a_chat_completion():
    transport = _Transport([_chat_response(PLAN)])

    generated = _generate(_generator(transport, api_key="secret-key"))

    assert generated.steps[0].capability == "catalog.metric"
    endpoint, headers, body = transport.requests[0]
    assert endpoint == "http://localhost:11434/v1/chat/completions"
    assert headers["Authorization"] == "Bearer secret-key"
    assert body["temperature"] == 0
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == 1_024
    assert body["messages"][0]["role"] == "system"
    assert "catalog.metric" in body["messages"][0]["content"]
    user = json.loads(body["messages"][1]["content"])
    assert user["allowed_capabilities"] == ["catalog.metric"]
    assert "org-1" not in json.dumps(user)


def test_chat_generator_strips_a_markdown_code_fence():
    transport = _Transport([_chat_response(f"```json\n{PLAN}\n```")])

    generated = _generate(_generator(transport))

    assert generated.goal == "read revenue"


def test_chat_generator_retries_transient_statuses():
    transport = _Transport([(503, b"temporarily unavailable"), _chat_response(PLAN)])

    _generate(_generator(transport))

    assert len(transport.requests) == 2


@pytest.mark.parametrize(
    "content",
    [
        None,
        "",
        "not json",
        json.dumps({"goal": "read revenue", "steps": []}),
        json.dumps({"goal": "different goal", "steps": [{"step_id": "s", "capability": "catalog.metric"}]}),
        json.dumps({"goal": "read revenue", "steps": [{"step_id": "s", "capability": "catalog.metric", "sql": "SELECT 1"}]}),
    ],
)
def test_chat_generator_rejects_missing_or_invalid_content(content):
    with pytest.raises(ModelProviderResponseError):
        _generate(_generator(_Transport([_chat_response(content)])))


def test_chat_generator_rejects_capabilities_outside_the_allowlist():
    plan = json.dumps(
        {
            "goal": "read revenue",
            "steps": [
                {"step_id": "export", "capability": "data.export", "arguments": {}}
            ],
        }
    )

    with pytest.raises(ModelProviderResponseError, match="allowlist"):
        _generate(_generator(_Transport([_chat_response(plan)])))


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        b'{"choices": []}',
        b'{"choices": [{"message": {}}]}',
        b'{"choices": [{"message": {"content": 42}}]}',
    ],
)
def test_chat_generator_rejects_malformed_completion_shapes(body):
    with pytest.raises(ModelProviderResponseError):
        _generate(_generator(_Transport([(200, body)])))
