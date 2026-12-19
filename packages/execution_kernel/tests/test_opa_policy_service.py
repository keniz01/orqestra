import json

import pytest

from execution_kernel import OpaPolicyService, PolicyDecisionRequest


class _Response:
    def __init__(self, body, *, status=200):
        self._body = json.dumps(body).encode()
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return self._body


def _request_data():
    return PolicyDecisionRequest(
        user_id="user-1",
        tenant_id="org-1",
        roles=frozenset({"viewer"}),
        capability="data.execute_read_query",
        database_id="analytics",
        connector_id="warehouse-1",
        tables=("customers",),
    )


def test_opa_policy_service_posts_bounded_input_and_parses_decision():
    captured = {}

    def opener(http_request, *, timeout):
        captured["url"] = http_request.full_url
        captured["timeout"] = timeout
        captured["body"] = json.loads(http_request.data)
        request_id = captured["body"]["input"]["request_id"]
        return _Response(
            {
                "result": {
                    "allowed": True,
                    "reason": "Allowed.",
                    "policy_version": "bundle-v1",
                    "decision_id": request_id,
                    "masked_columns": ["email"],
                }
            }
        )

    result = OpaPolicyService(
        "http://opa:8181",
        timeout_seconds=0.5,
        opener=opener,
    ).decide(_request_data())

    assert captured["url"] == "http://opa:8181/v1/data/gateway/evaluate"
    assert captured["timeout"] == 0.5
    assert captured["body"]["input"]["principal"]["org_id"] == "org-1"
    assert captured["body"]["input"]["tenant_id"] == "org-1"
    request_id = captured["body"]["input"]["request_id"]
    assert request_id
    assert result["provenance"]["decision_id"] == request_id
    assert result["allowed"] is True
    assert result["masked_columns"] == ("email",)
    assert result["provenance"]["policy_version"] == "bundle-v1"


def test_opa_policy_service_reports_health():
    captured = {}

    def opener(http_request, *, timeout):
        captured["url"] = http_request.full_url
        captured["method"] = http_request.method
        captured["timeout"] = timeout
        return _Response({}, status=204)

    service = OpaPolicyService(
        "http://opa:8181",
        timeout_seconds=0.5,
        opener=opener,
    )

    assert service.check_ready() is True
    assert captured == {
        "url": "http://opa:8181/health",
        "method": "GET",
        "timeout": 0.5,
    }


def test_opa_policy_service_reports_unavailable_health():
    def opener(*_args, **_kwargs):
        raise TimeoutError

    service = OpaPolicyService("http://opa:8181", opener=opener)

    assert service.check_ready() is False


@pytest.mark.parametrize(
    "result",
    [
        {"allowed": "yes", "reason": "bad", "policy_version": "v1"},
        {"allowed": False, "reason": "", "policy_version": "v1"},
        {"allowed": False, "reason": "bad", "policy_version": ""},
        {"allowed": False, "reason": "bad", "policy_version": "v1"},
        {"allowed": False, "reason": "bad", "policy_version": "v1", "decision_id": "  "},
        {"allowed": False, "reason": "bad", "policy_version": "v1", "decision_id": 123},
        {"allowed": False, "reason": "bad", "policy_version": "v1", "masked_columns": "email"},
    ],
)
def test_opa_policy_service_rejects_malformed_decisions(result):
    with pytest.raises(ValueError):
        OpaPolicyService(
            "http://opa:8181",
            opener=lambda *_args, **_kwargs: _Response({"result": result}),
        ).decide(_request_data())


def test_opa_policy_service_rejects_missing_result():
    with pytest.raises(ValueError, match="malformed"):
        OpaPolicyService(
            "http://opa:8181",
            opener=lambda *_args, **_kwargs: _Response({}),
        ).decide(_request_data())


def test_opa_policy_service_rejects_non_success_http_status():
    with pytest.raises(ConnectionError, match="OPA request failed"):
        OpaPolicyService(
            "http://opa:8181",
            opener=lambda *_args, **_kwargs: _Response(
                {
                    "result": {
                        "allowed": True,
                        "reason": "must not be accepted",
                        "policy_version": "v1",
                        "decision_id": "decision-1",
                    }
                },
                status=500,
            ),
        ).decide(_request_data())
