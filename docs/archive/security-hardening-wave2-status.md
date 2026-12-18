# Security Hardening Wave 2 — Status Report

**As of:** 2026-12-11
**Baseline program:** `docs/archive/security-hardening-wave2-handoff.md`

Wave 2 moved the remaining security boundaries from contracts into
production-capable integrations. Every repository-side exit criterion is
implemented and CI-verified; production cutover evidence remains
operator-owned and is itemized below. Superseded paths were removed in
Wave 3 (see `docs/security-hardening-wave3-status.md`); only production
cutover evidence remains gated (workstream G residue).

## Workstream outcomes

| Workstream | Status | Evidence |
|---|---|---|
| A. Database roles & tenant isolation | Complete (repository) | Deployment role provisioning (`scripts/provision-postgres-roles.sql`), forced-RLS acceptance for every retained tenant table, missing/mismatched-context fail-closed tests, one shared `set_tenant_context` helper (#122, #125). Production role application is operator action 3. |
| B. Connector secrets & egress | Complete (repository) | Server-owned `SecretReference` resolution only, fail-closed secret decoding, egress denial proven before secret resolution and any connection (#121). Production secrets/network policy are operator actions 2 and 4. |
| C. Verification gates | Complete | Deterministic gate table in `docs/security-hardening-wave2-operations.md`; new `ruff check --select F` lint gate (#126); Bandit/Semgrep/CodeQL/gitleaks/Trivy active; zero gate findings (register holds 1 accurate standing exception). OWASP ZAP deferred to an isolated test deployment. |
| D. Governance & data lifecycle | Complete (repository boundaries) | Tenant-scoped fail-closed Presidio redaction (#119), redact-before-send OpenMetadata submission with audited outcomes (#127), tenant-scoped auditable memory retention/deletion with live RLS acceptance (#128). Live endpoint verification is operator action 7. |
| E. Query-pipeline consolidation | Complete | One server-owned session core (`execute_read_only_statement`) behind both the connector and control executors; parity tests (#124). |
| F. Temporal migration | Contracts complete; cutover pending | Deterministic export preflight with checksums (#120); tenant-scoped workflow IDs, bounded-retry/timeout activities, lost-response idempotency, cancellation/failure terminal audit events, shadow verification — proven by time-skipping tests (#129). Provisioned namespace, dual-run metrics, and caller cutover are operator action 6. |
| G. Remove superseded paths | Packaging closed; removal landed in Wave 3 | SQLite authority and in-memory store references are banned from production control API code by `scripts/check-security-baseline.sh` (now genuinely executed in CI — see Findings). Workflow reliability tables and code were deleted by `migrations/002_drop_legacy_workflow_engine.sql` after export/replay rehearsal (Wave 3-E). Exception register: 1 accurate entry. |
| H. Deployment hardening | Complete | Dockerfile/pyproject dependency parity fixed and drift-guarded; production images pinned by digest; secret-file settings authoritative over environment; production startup prerequisites enforced (incl. embeddings); rollback/rotation/incident/evidence-retention runbook (#130). |

## Operator-owned blockers (definition of done)

Wave 2 is not production-complete until the operator records evidence for:

1. **OIDC** — provisioned issuer/client/redirect + acceptance evidence (action 1).
2. **Secrets** — per-connector AWS Secrets Manager entries, rotation evidence (action 2).
3. **PostgreSQL roles** — provisioning script applied per tenant DB + role smoke tests (action 3).
4. **Egress** — production network policy enforcing the host/port allowlist (action 4).
5. **WORM audit** — Object Lock compliance-mode bucket + retention/legal-hold policy (action 5).
6. **Temporal** — production namespace/worker/TLS/backup, dual-run window, caller cutover, historical-state verification (action 6). Unlocks workstream G removal.
7. **Presidio/OpenMetadata** — authenticated production endpoints; classification, lineage, retention, deletion records (action 7).
8. **Deferred hardening** — OWASP ZAP against an isolated test deployment; Python type-checking gate once a clean baseline exists.

## Findings during Wave 2 (all fixed)

- `execution_kernel.policy_service` referenced `DecisionProvenance` without importing it (latent `NameError`); fixed with the lint gate (#126).
- `Dockerfile.control` was missing `authlib`, `redis`, and `temporalio` versus `pyproject.toml` (image would crash on import); synced and drift-guarded (#130).
- The `security-baseline` CI job had been passing vacuously (`rg` absent from the runner); the script now fails loudly without ripgrep and CI installs it, so every baseline ban genuinely executes (#131).
- Four duplicated settings loaders disagreed on secret-file support (session auth was environment-only); consolidated with secret-file precedence (#130).
- One semgrep Django-rule false positive on Temporal activity parameters; resolved by accurate naming (no suppression without evidence) (#129).

## Validation

The delivery checklist in `docs/archive/security-hardening-wave2-handoff.md` is green
on `main`: full pytest suite, Ruff F gate, `pip-audit`, Compose validators,
security baseline (now genuinely executed), OPA tests, and live PostgreSQL
acceptance.
