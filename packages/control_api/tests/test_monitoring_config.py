from __future__ import annotations

import json
import re
from pathlib import Path

from control_api.observability import RequestMetrics, render_prometheus

MONITORING = (
    Path(__file__).resolve().parents[3] / "deploy" / "monitoring"
)
_METRIC = re.compile(r"orqestra_[a-z0-9_]+")
_EXPECTED_ALERTS = {
    "OrqestraAuthenticationFailures",
    "OrqestraProviderFailures",
    "OrqestraProviderCircuitOpen",
    "OrqestraCapabilityDenials",
    "OrqestraRequestLatencyHigh",
    "OrqestraReadinessFailures",
    "OrqestraWorkflowFailures",
    "OrqestraAuditDeliveryFailure",
}


def _emitted_metric_names() -> set[str]:
    metrics = RequestMetrics()
    metrics.record("request", 200, 0.1)
    metrics.record_shadow(True)
    metrics.record_readiness(True)
    metrics.record_workflow("completed")
    metrics.record_policy(True)
    metrics.record_provider_event("failure")
    metrics.record_audit_delivery_failure()
    body = render_prometheus(metrics).decode("utf-8")
    return {
        line.split("{", 1)[0].split(" ", 1)[0]
        for line in body.splitlines()
        if line and not line.startswith("#")
    }


def _assert_referenced_metrics_exist(expressions: list[str]) -> None:
    emitted = _emitted_metric_names()
    referenced = {
        name for expression in expressions for name in _METRIC.findall(expression)
    }
    assert referenced, "expected at least one metric reference"
    missing = referenced - emitted
    assert not missing, f"referenced metrics are not emitted: {sorted(missing)}"


def test_every_documented_threshold_has_a_prometheus_rule():
    rules = (MONITORING / "prometheus-rules.yml").read_text(encoding="utf-8")

    alerts = re.findall(r"^\s*- alert: (\S+)$", rules, flags=re.MULTILINE)
    expressions = re.findall(r"^\s*expr: (.+)$", rules, flags=re.MULTILINE)

    assert set(alerts) == _EXPECTED_ALERTS
    assert len(alerts) == len(set(alerts))
    _assert_referenced_metrics_exist(expressions)


def test_grafana_dashboard_targets_only_emitted_metrics():
    dashboard = json.loads(
        (MONITORING / "grafana-dashboard.json").read_text(encoding="utf-8")
    )

    panels = dashboard["panels"]
    assert panels
    expressions = [
        target["expr"] for panel in panels for target in panel["targets"]
    ]
    _assert_referenced_metrics_exist(expressions)
