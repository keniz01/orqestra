# Security sign-off packet

**Status:** Awaiting operator signature
**As of:** 2026-12-21
**Scope:** Local staging baseline, governed read-only workflows (L2/L3)
**Related:** `docs/security-hardening-plan.md`,
`docs/security-exception-register.md`,
`docs/network-egress-allowlist.md`,
`docs/product-requirements-next-session.md`

This packet records the evidence available for a security review. It is not a
sign-off by itself, and it does not substitute for production acceptance
against real external services. The decision and signature belong to the
accountable owner.

## 1. System under review

Orqestra: a governed, read-only data-access platform. A principal is
authenticated through OIDC, a workflow is planned from goal + catalog context,
each capability is authorized by OPA, executed through the kernel against a
tenant database, and the result is assembled into an evidence-backed report
with a hash-chained audit ledger.

## 2. Repository gates

| Gate | Where | Result |
|---|---|---|
| Unit/integration suite | `python -m pytest -q` (CI `python`) | Passing |
| Dependency audit | `pip-audit --skip-editable` | Passing |
| Python lint | `ruff check --select F packages tests` | Passing |
| Type check | `mypy packages/*/` | Passing |
| Frontend lint/build | `npm run lint`, `npm run build` | Passing |
| Compose validation | `validate-compose.sh`, `validate-wave2-compose.sh` | Passing |
| OPA policy tests | `scripts/test-opa.sh` | Passing |
| Security baseline | `scripts/check-security-baseline.sh` | Passing |
| Docs gate | `scripts/check-docs.sh` | Passing |
| SAST | Bandit (high), Semgrep, CodeQL | Passing |
| Secrets scan | gitleaks | Passing |
| Container scan | Trivy on the control image | Passing |
| ZAP baseline | scheduled isolated-stack scan (CI dispatch 48949063959) | Success |

## 3. Live staging evidence (2026-12-21)

| Area | Evidence |
|---|---|
| Full live suite | `scripts/test-live-postgres.sh`: 72 passed, 0 skipped |
| Embedding worker | write → durable job → worker → 1536-dim vector retrieval against Ollama |
| Model provider | chat-completions typed plan through Ollama (structurally valid, allowlisted capability) |
| OIDC | Keycloak issuer, client, redirect URI, tenant/role claims, and signing-key rotation verified |
| Tenant roles | read allowed, write denied, RLS bypass denied, missing tenant context returns no rows |
| Connector secret | `connectors/org-1/default` in the local secret manager, least-privilege reader login verified |
| WORM audit | real `S3ObjectLockAuditSink` against an Object Lock store: COMPLIANCE retention set; delete, retention shortening, and overwrite denied; evidence hash intact |
| Presidio | live PII redaction verified; cross-tenant redaction denied |
| Prompt injection | deterministic guardrail evals pass |

## 4. Residual risks and limitations

- Production infrastructure evidence does not exist yet: the scheduled ZAP
  baseline is unauthenticated (an authenticated isolated-stack scan was
  verified locally on 2026-12-21); egress policy enforcement, real WORM
  storage, Temporal TLS/backup/cutover, and secrets rotation run against local
  emulation or are outstanding (see the PRD F-16–F-24).
- The OIDC provider deployment exception (#71) expires 2027-03-31; renewal
  needs updated evidence.
- Local Object Lock storage proves application behavior and storage-level
  retention, not a certified compliant archive.
- No penetration test or formal security assessment has been performed.

## 5. Decision

- [ ] Approve for local staging operations
- [ ] Approve with conditions (list below)
- [ ] Reject

Conditions:

```text

```

## 6. Signature

| Field | Value |
|---|---|
| Name | |
| Role | |
| Organization | |
| Date | |
| Signature | |

Signing acknowledges the residual risks in section 4 and the exceptions in
`docs/security-exception-register.md`. It does not waive them.
