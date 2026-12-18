# Operational controls

**Status:** Living reference
**As of:** 2026-12-18

The control service applies bounded request handling before authentication and
workflow execution:

- `ORQESTRA_MAX_CONCURRENT_REQUESTS` defaults to `32`.
- `ORQESTRA_MAX_REQUEST_BYTES` defaults to `16384`.
- `ORQESTRA_MAX_GOAL_CHARS` defaults to `2000`.
- `X-Request-ID` is accepted only when it contains bounded, log-safe characters;
  otherwise the service generates a new correlation ID.
- `/readyz` checks tenant configuration, control-plane PostgreSQL, OPA, and
  Redis session readiness. It returns `503` without exposing dependency
  details.

The WSGI boundary records status counters and cumulative route durations through
`RequestMetrics`, and emits structured log fields for request rejection and
failure correlation. Metrics exporters can consume `app._wsgi.metrics` without
changing the request contract.

Initial alert thresholds for deployment dashboards are:

| Signal | Alert threshold |
| --- | --- |
| Authentication failures | 10 per minute |
| Provider failures | 5 per minute or circuit open |
| Denied capabilities | Any sustained increase over 1 minute |
| p95 request latency | More than 2 seconds for 5 minutes |
| Readiness failures | 3 consecutive probes |
| Workflow step failures | Any step exhausting its retry budget |
| Control-plane database errors | Any error rate above 0 |

Thresholds are starting operational defaults and should be tuned from staging
traffic before production launch.
