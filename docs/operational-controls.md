# Operational controls

**Status:** Living reference
**As of:** 2026-12-18

The control service applies bounded request handling before authentication and
workflow execution:

- `ORQESTRA_MAX_CONCURRENT_REQUESTS` defaults to `32`.
- `ORQESTRA_MAX_CONCURRENT_EXECUTIONS_PER_TENANT` defaults to `4`. Goal
  submissions and approval resumes acquire a non-blocking, tenant-keyed
  execution lease; rejection returns `429` without starting work.
- `ORQESTRA_EXECUTION_QUOTA_LEASE_TTL_SECONDS` defaults to `300` and is bounded
  to `1..3600` seconds. Production uses atomic Redis leases shared by control
  replicas; the process-local quota remains available for isolated tests.
- `ORQESTRA_MAX_REQUEST_BYTES` defaults to `16384`.
- `ORQESTRA_MAX_GOAL_CHARS` defaults to `2000`.
- Server-owned numeric settings are fail-closed and bounded at startup:
  request and per-tenant execution concurrency are each `1..1024`, request
  bytes are `1..10000000`, goal
  characters are `1..100000`, model/provider and redaction timeouts are
  `0.1..300` seconds, OPA timeout is `0.1..60` seconds, replans are `0..10`,
  approval TTL is `1..604800` seconds, and embedding input is
  `1..1000000` characters.
- Redis leases are bounded rather than durable execution records: if an
  execution outlives its lease TTL, another replica may acquire capacity.
  Set the TTL above the maximum expected execution duration; use a durable
  workflow lease or fencing token if stronger guarantees are required.
- `X-Request-ID` is accepted only when it contains bounded, log-safe characters;
  otherwise the service generates a new correlation ID.
- `/readyz` checks tenant configuration, control-plane PostgreSQL, OPA, and
  Redis session readiness. It returns `503` without exposing dependency
  details.

The WSGI boundary records status counters and latency histograms through
`RequestMetrics`, and emits structured log fields for request rejection and
failure correlation. When `ORQESTRA_METRICS_ENABLED=true`, the control service
exposes the same data as Prometheus text at `/metrics`; the endpoint is
unauthenticated, so keep the control port on a trusted network. Readiness
probes, OPA decisions, workflow outcomes, model provider failures and circuit
openings, shadow comparisons, and immutable audit delivery failures are
recorded alongside HTTP counters.

Initial alert thresholds for deployment dashboards are:

| Signal | Alert threshold | Metric |
| --- | --- | --- |
| Authentication failures | 10 per minute | `orqestra_http_requests_total{status="401"}` / `{status="403"}` |
| Provider failures | 5 per minute or circuit open | `orqestra_model_provider_events_total{event="failure"}` / `{event="circuit_open"}` |
| Denied capabilities | Any sustained increase over 1 minute | `orqestra_policy_decisions_total{decision="deny"}` |
| p95 request latency | More than 2 seconds for 5 minutes | `orqestra_http_request_duration_seconds_bucket` |
| Readiness failures | 3 consecutive probes | `orqestra_readiness_checks_total{result="not_ready"}` |
| Workflow step failures | Any step exhausting its retry budget | `orqestra_workflow_outcomes_total{state="failed"}` |
| Control-plane database errors | Any error rate above 0 | `orqestra_audit_delivery_failures_total`, readiness |

The Prometheus rules and Grafana dashboard artifacts live in
`deploy/monitoring/`. Thresholds are starting operational defaults and should
be tuned from staging traffic before production launch.
