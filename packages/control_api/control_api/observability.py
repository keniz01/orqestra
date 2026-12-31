"""Small dependency-free request observability primitives."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from threading import Lock
from time import monotonic
from typing import cast

DURATION_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0)
_WORKFLOW_STATES = frozenset(
    {"pending", "running", "completed", "partial", "failed", "blocked", "cancelled"}
)
_PROVIDER_EVENTS = frozenset({"failure", "circuit_open"})
_SIGNAL_FAMILIES = (
    (
        "shadow",
        "orqestra_shadow_verifications_total",
        "outcome",
        "Dual-run shadow comparison outcomes.",
    ),
    (
        "readiness",
        "orqestra_readiness_checks_total",
        "result",
        "Readiness probe results.",
    ),
    (
        "workflow",
        "orqestra_workflow_outcomes_total",
        "state",
        "Terminal governed workflow outcomes.",
    ),
    (
        "policy",
        "orqestra_policy_decisions_total",
        "decision",
        "OPA policy decisions.",
    ),
    (
        "provider",
        "orqestra_model_provider_events_total",
        "event",
        "Model provider failure and circuit events.",
    ),
    (
        "binding",
        "orqestra_tenant_binding_events_total",
        "event",
        "Tenant binding cache and reconciliation events.",
    ),
)


class RequestMetrics:
    """Thread-safe counters, signals, and a latency histogram."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._counts: Counter[str] = Counter()
        self._duration_sums: dict[str, float] = {}
        self._duration_counts: Counter[str] = Counter()
        self._duration_buckets: dict[str, list[int]] = {}
        self._signals: Counter[str] = Counter()

    def record(self, route: str, status: int, duration_seconds: float) -> None:
        if duration_seconds < 0:
            raise ValueError("duration_seconds must not be negative")
        key = f"{route}:{status}"
        with self._lock:
            self._counts[key] += 1
            self._duration_sums[route] = (
                self._duration_sums.get(route, 0.0) + duration_seconds
            )
            self._duration_counts[route] += 1
            buckets = self._duration_buckets.setdefault(
                route, [0] * len(DURATION_BUCKETS)
            )
            for index, bound in enumerate(DURATION_BUCKETS):
                if duration_seconds <= bound:
                    buckets[index] += 1

    def record_shadow(self, matched: bool) -> None:
        """Count one dual-run shadow comparison outcome."""
        self._signal("shadow", "matched" if matched else "diverged")

    def record_readiness(self, ready: bool) -> None:
        """Count one readiness probe result."""
        self._signal("readiness", "ready" if ready else "not_ready")

    def record_workflow(self, state: str) -> None:
        """Count one terminal governed workflow outcome."""
        if state not in _WORKFLOW_STATES:
            raise ValueError("unknown workflow state")
        self._signal("workflow", state)

    def record_policy(self, allowed: bool) -> None:
        """Count one OPA policy decision."""
        self._signal("policy", "allow" if allowed else "deny")

    def record_provider_event(self, event: str) -> None:
        """Count one model provider failure or circuit event."""
        if event not in _PROVIDER_EVENTS:
            raise ValueError("unknown model provider event")
        self._signal("provider", event)

    def record_audit_delivery_failure(self) -> None:
        """Count one failed immutable audit delivery."""
        self._signal("audit", "delivery_failure")

    def record_binding_event(self, event: str) -> None:
        """Count a tenant binding cache or reconciliation event."""
        self._signal("binding", event)

    def _signal(self, kind: str, value: str) -> None:
        with self._lock:
            self._signals[f"{kind}:{value}"] += 1

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "requests": dict(self._counts),
                "duration_seconds": dict(self._duration_sums),
                "duration_count": dict(self._duration_counts),
                "duration_buckets": {
                    route: tuple(values)
                    for route, values in self._duration_buckets.items()
                },
                "signals": dict(self._signals),
            }


def render_prometheus(metrics: RequestMetrics) -> bytes:
    """Render the metrics snapshot in the Prometheus text exposition format."""

    snapshot = metrics.snapshot()
    requests = cast(dict[str, int], snapshot["requests"])
    duration_sums = cast(dict[str, float], snapshot["duration_seconds"])
    duration_counts = cast(dict[str, int], snapshot["duration_count"])
    duration_buckets = cast(dict[str, tuple[int, ...]], snapshot["duration_buckets"])
    signals = cast(dict[str, int], snapshot["signals"])

    lines: list[str] = []
    _family(
        lines,
        "orqestra_http_requests_total",
        "HTTP requests handled by the control boundary.",
        (
            f'orqestra_http_requests_total{{route="{_label(key.rsplit(":", 1)[0])}",'
            f'status="{_label(key.rsplit(":", 1)[1])}"}} {count}'
            for key, count in sorted(requests.items())
        ),
    )
    if duration_counts:
        lines.append(
            "# HELP orqestra_http_request_duration_seconds "
            "Control boundary request duration."
        )
        lines.append("# TYPE orqestra_http_request_duration_seconds histogram")
        for route in sorted(duration_counts):
            label = _label(route)
            for bound, value in zip(
                DURATION_BUCKETS, duration_buckets.get(route, ())
            ):
                lines.append(
                    f'orqestra_http_request_duration_seconds_bucket{{route="{label}",'
                    f'le="{bound:g}"}} {value}'
                )
            lines.append(
                f'orqestra_http_request_duration_seconds_bucket{{route="{label}",'
                f'le="+Inf"}} {duration_counts[route]}'
            )
            lines.append(
                f'orqestra_http_request_duration_seconds_sum{{route="{label}"}} '
                f"{duration_sums[route]}"
            )
            lines.append(
                f'orqestra_http_request_duration_seconds_count{{route="{label}"}} '
                f"{duration_counts[route]}"
            )
    for kind, name, label_name, help_text in _SIGNAL_FAMILIES:
        prefix = f"{kind}:"
        _family(
            lines,
            name,
            help_text,
            (
                f'{name}{{{label_name}="{_label(key[len(prefix):])}"}} {count}'
                for key, count in sorted(signals.items())
                if key.startswith(prefix)
            ),
        )
    failures = signals.get("audit:delivery_failure", 0)
    if failures:
        _family(
            lines,
            "orqestra_audit_delivery_failures_total",
            "Immutable audit evidence delivery failures.",
            [f"orqestra_audit_delivery_failures_total {failures}"],
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def _family(
    lines: list[str],
    name: str,
    help_text: str,
    samples: Iterable[str],
) -> None:
    rendered = list(samples)
    if not rendered:
        return
    lines.append(f"# HELP {name} {help_text}")
    lines.append(f"# TYPE {name} counter")
    lines.extend(rendered)


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def request_id(environ: dict[str, object]) -> str:
    value = str(environ.get("HTTP_X_REQUEST_ID", "")).strip()
    if value and len(value) <= 128 and all(
        character.isalnum() or character in "-._" for character in value
    ):
        return value
    import uuid

    return uuid.uuid4().hex


def started() -> float:
    return monotonic()
