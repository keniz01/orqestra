from __future__ import annotations

import asyncio
import json

from control_api import AsgiGovernedReadApplication
from execution_kernel import Principal


class Resolver:
    def resolve(self, environ):
        return Principal("user-1", "org-1", frozenset({"viewer"}))


class Control:
    def submit(self, principal, request):
        raise AssertionError("health endpoint must not invoke control")

    def report_for(self, principal, trace_id):
        return None

    def reports_for(self, principal, *, limit):
        self.limit = limit
        return ()


def call(app, scope, messages):
    received = iter(messages)
    sent = []

    async def receive():
        return next(received)

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent


def test_asgi_health_endpoint_is_unauthenticated():
    sent = call(
        AsgiGovernedReadApplication(Control(), Resolver()),
        {"type": "http", "path": "/healthz", "method": "GET", "headers": []},
        [],
    )

    assert sent[0]["status"] == 200
    assert json.loads(sent[1]["body"]) == {"status": "ok"}


def test_asgi_readiness_endpoint_returns_service_unavailable_when_not_ready():
    sent = call(
        AsgiGovernedReadApplication(
            Control(), Resolver(), readiness_check=lambda: False
        ),
        {"type": "http", "path": "/readyz", "method": "GET", "headers": []},
        [],
    )

    assert sent[0]["status"] == 503
    assert json.loads(sent[1]["body"]) == {"status": "not_ready"}


def test_asgi_bridges_authenticated_request_to_wsgi_boundary():
    sent = call(
        AsgiGovernedReadApplication(Control(), Resolver()),
        {"type": "http", "path": "/api/workflows/nope", "method": "GET", "headers": []},
        [{"type": "http.request", "body": b"", "more_body": False}],
    )

    assert sent[0]["status"] == 404
    assert json.loads(sent[1]["body"]) == {"error": "Report not found."}


def test_asgi_forwards_the_query_string_to_the_wsgi_boundary():
    control = Control()
    sent = call(
        AsgiGovernedReadApplication(control, Resolver()),
        {
            "type": "http",
            "path": "/api/workflows",
            "query_string": b"limit=2",
            "method": "GET",
            "headers": [],
        },
        [{"type": "http.request", "body": b"", "more_body": False}],
    )

    assert sent[0]["status"] == 200
    assert control.limit == 2


def test_asgi_metrics_are_hidden_by_default():
    sent = call(
        AsgiGovernedReadApplication(Control(), Resolver()),
        {"type": "http", "path": "/metrics", "method": "GET", "headers": []},
        [],
    )

    assert sent[0]["status"] == 404


def test_asgi_metrics_render_when_enabled():
    from control_api import RequestMetrics

    metrics = RequestMetrics()
    metrics.record_readiness(False)
    sent = call(
        AsgiGovernedReadApplication(
            Control(), Resolver(), metrics=metrics, metrics_enabled=True
        ),
        {"type": "http", "path": "/metrics", "method": "GET", "headers": []},
        [],
    )

    assert sent[0]["status"] == 200
    assert (
        b"text/plain; version=0.0.4"
        in dict(sent[0]["headers"])[b"content-type"]
    )
    assert b'orqestra_readiness_checks_total{result="not_ready"} 1' in sent[1]["body"]


def test_asgi_readiness_probe_is_recorded():
    from control_api import RequestMetrics

    metrics = RequestMetrics()
    call(
        AsgiGovernedReadApplication(
            Control(), Resolver(), readiness_check=lambda: False, metrics=metrics
        ),
        {"type": "http", "path": "/readyz", "method": "GET", "headers": []},
        [],
    )

    assert metrics.snapshot()["signals"]["readiness:not_ready"] == 1


def test_asgi_scim_route_forwards_tenant_token_requests():
    from control_api.directory import ScimResult

    class _Scim:
        def __init__(self):
            self.calls = []

        def handle(self, **kwargs):
            self.calls.append(kwargs)
            return ScimResult(200, {"schemas": ["test"]})

    scim = _Scim()
    sent = call(
        AsgiGovernedReadApplication(Control(), Resolver(), scim=scim),
        {
            "type": "http",
            "path": "/scim/v2/Users",
            "query_string": b"count=1",
            "method": "GET",
            "headers": [(b"authorization", b"Bearer token-1")],
        },
        [{"type": "http.request", "body": b"", "more_body": False}],
    )

    assert sent[0]["status"] == 200
    assert dict(sent[0]["headers"])[b"content-type"] == b"application/scim+json"
    assert scim.calls[0]["authorization"] == "Bearer token-1"
    assert scim.calls[0]["query"] == {"count": "1"}


def test_asgi_scim_route_is_absent_without_a_directory_service():
    sent = call(
        AsgiGovernedReadApplication(Control(), Resolver()),
        {"type": "http", "path": "/scim/v2/Users", "method": "GET", "headers": []},
        [],
    )

    assert sent[0]["status"] == 404


def test_asgi_mcp_route_dispatches_post_requests_and_records_metrics():
    from control_api import RequestMetrics

    class _Mcp:
        def __init__(self):
            self.calls = []

        def handle(self, *, authorization, body):
            self.calls.append((authorization, body))
            return 200, {"jsonrpc": "2.0", "id": 1, "result": {}}

    mcp = _Mcp()
    metrics = RequestMetrics()
    sent = call(
        AsgiGovernedReadApplication(
            Control(), Resolver(), mcp=mcp, metrics=metrics
        ),
        {
            "type": "http",
            "path": "/api/mcp",
            "method": "POST",
            "headers": [(b"authorization", b"Bearer token-1")],
        },
        [{"type": "http.request", "body": b'{"jsonrpc":"2.0"}', "more_body": False}],
    )

    assert sent[0]["status"] == 200
    assert mcp.calls == [("Bearer token-1", b'{"jsonrpc":"2.0"}')]
    assert metrics.snapshot()["requests"]["mcp:200"] == 1


def test_asgi_mcp_route_requires_configuration_and_post():
    sent = call(
        AsgiGovernedReadApplication(Control(), Resolver()),
        {"type": "http", "path": "/api/mcp", "method": "POST", "headers": []},
        [],
    )
    assert sent[0]["status"] == 404

    class _Mcp:
        def handle(self, *, authorization, body):
            raise AssertionError("GET must not dispatch")

    sent = call(
        AsgiGovernedReadApplication(Control(), Resolver(), mcp=_Mcp()),
        {"type": "http", "path": "/api/mcp", "method": "GET", "headers": []},
        [],
    )
    assert sent[0]["status"] == 405
