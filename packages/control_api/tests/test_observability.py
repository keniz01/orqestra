from __future__ import annotations

import pytest

from control_api.observability import RequestMetrics, render_prometheus


def _rendered(metrics: RequestMetrics) -> str:
    return render_prometheus(metrics).decode("utf-8")


def test_http_requests_render_as_a_counter_with_a_histogram():
    metrics = RequestMetrics()
    metrics.record("workflow", 200, 0.2)
    metrics.record("workflow", 500, 3.0)

    body = _rendered(metrics)

    assert (
        'orqestra_http_requests_total{route="workflow",status="200"} 1' in body
    )
    assert (
        'orqestra_http_requests_total{route="workflow",status="500"} 1' in body
    )
    assert (
        'orqestra_http_request_duration_seconds_bucket{route="workflow",le="0.25"} 1'
        in body
    )
    assert (
        'orqestra_http_request_duration_seconds_bucket{route="workflow",le="5"} 2'
        in body
    )
    assert (
        'orqestra_http_request_duration_seconds_bucket{route="workflow",le="+Inf"} 2'
        in body
    )
    assert (
        'orqestra_http_request_duration_seconds_count{route="workflow"} 2' in body
    )


def test_operational_signals_render_with_their_labels():
    metrics = RequestMetrics()
    metrics.record_shadow(True)
    metrics.record_readiness(False)
    metrics.record_workflow("failed")
    metrics.record_policy(False)
    metrics.record_provider_event("circuit_open")
    metrics.record_audit_delivery_failure()

    body = _rendered(metrics)

    assert 'orqestra_shadow_verifications_total{outcome="matched"} 1' in body
    assert 'orqestra_readiness_checks_total{result="not_ready"} 1' in body
    assert 'orqestra_workflow_outcomes_total{state="failed"} 1' in body
    assert 'orqestra_policy_decisions_total{decision="deny"} 1' in body
    assert 'orqestra_model_provider_events_total{event="circuit_open"} 1' in body
    assert "orqestra_audit_delivery_failures_total 1" in body


def test_empty_metrics_render_an_empty_document():
    assert _rendered(RequestMetrics()) == "\n"


def test_label_values_are_escaped():
    metrics = RequestMetrics()
    metrics.record('we"ird\\route\nnext', 200, 0.1)

    body = _rendered(metrics)

    assert 'route="we\\"ird\\\\route\\nnext"' in body


def test_unknown_signals_and_negative_durations_are_rejected():
    metrics = RequestMetrics()

    with pytest.raises(ValueError, match="workflow state"):
        metrics.record_workflow("exploded")
    with pytest.raises(ValueError, match="provider event"):
        metrics.record_provider_event("melted")
    with pytest.raises(ValueError, match="negative"):
        metrics.record("request", 200, -1.0)
