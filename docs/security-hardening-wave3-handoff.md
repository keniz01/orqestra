# Security Hardening Wave 3 Handoff

**Status:** Complete in local staging (see `docs/security-hardening-wave3-status.md`); no production environment exists, so production provisioning/cutover are deferred operator actions, not blockers
**As of:** 2026-12-12
**Repository:** `keniz01/orqestra`
**Baseline:** `main` at `360ffc7` (Wave 2 status report, PR #132)

## Wave 2 baseline

Wave 2 is merged and CI-verified through PRs #118–#132
(`docs/security-hardening-wave2-status.md` has the per-workstream evidence
map). It delivered:

- forced-RLS tenant isolation acceptance for every retained table, deployment
  role provisioning, and one shared tenant-context helper;
- server-owned connector secrets with fail-closed decoding and egress denial
  proven before any connection;
- the full verification-gate set (tests, Ruff lint gate, pip-audit, OPA,
  security baseline — now genuinely executed in CI — Bandit, Semgrep, CodeQL,
  gitleaks, Trivy, live PostgreSQL);
- the consolidated governed query pipeline (one session core, parity tests);
- tenant-scoped Presidio redaction, redact-before-send OpenMetadata
  submission, and auditable memory retention/deletion boundaries;
- Temporal workflow contracts (deterministic tenant-scoped IDs, bounded
  retries/timeouts, lost-response idempotency, auditable terminal states,
  shadow verification) proven by time-skipping tests, plus the deterministic
  legacy-state export preflight;
- deployment hardening: secret-file-precedence settings, production startup
  prerequisites (OIDC, Redis, OPA, PostgreSQL, WORM, embeddings), digest-pinned
  production images, and a Dockerfile/pyproject drift guard.

The worktree is clean. The full validation checklist below passes on `main`.

## Session status — remaining work (2026-12-12)

Wave 3A is complete and merged; 3C-G is complete and CI-verified (dispatch
run 48949063959, see below). The remaining workstreams are evidence-gated
as noted.

**Completed**

- **3A-A Container hardening** (#135): postgres `cap_drop/security_opt` + uid-scoped socket tmpfs (was a latent boot failure); redis runs as `redis` user; drift guard asserts hardening directives on every main-compose service.
- **3A-B Dependency pruning** (#134): `pyjwt` removed (zero importers); all other deps audited as live.
- **3A-C Type checking** (#136): `mypy packages/*/` clean (84 production files, tests excluded by config) as required CI job `python-typecheck`. Fixed 115 errors incl. a real OIDC slots-claims bug (`cls.<attr>` on a slots dataclass returns a descriptor — default claim names were broken when env vars unset; regression test in `test_oidc_client.py`).
- **3C-G ZAP gate (repository side)** (#137, #138, #140, #141, #142): nginx security headers added (ZAP-found, now PASS); control `redis_password` mount bug fixed; `scripts/run-zap-baseline.sh` + `scripts/zap-baseline.conf` + weekly workflow `.github/workflows/zap-baseline.yml` booting an isolated stack with generated credentials. Verified locally end-to-end (0 FAIL, 2 INFO, exit 0) and in CI: dispatch run 48949063959 on `main` at `070964d` completed `success` (all steps green; scan `FAIL-NEW: 0 WARN-NEW: 0 INFO: 2 PASS: 66`). Main at `31e3c96` (docs-only since) is green on CI and security-gates.

**Immediate next action**

- None unblocked. 3C-G verification is closed (run 48949063959 above).
  Progress on 3B-D/3C-H requires operator evidence for actions 6/7 (see
  Remaining); E and F must not start before D evidence exists. CI pitfalls
  already fixed for ZAP reruns: secret files must be mode 644 for container
  uids on Linux; scan needs host networking (`ZAP_NETWORK=host`) to reach
  the loopback-published port.

**Remaining (evidence-gated)**

- **3B-D Temporal cutover** — blocked on operator action 6 (provisioned namespace). First repo steps when unblocked: dual-run/shadow wiring in `control_api`, caller switch behind config, historical replay verification via `shadow_verify`.
- **3B-E Custom engine removal** — blocked on D evidence. Delete reliability code/tables + migration; do not start early.
- **3C-F SQLite/in-memory removal (#73)** — blocked on E. Migrate tests to PG/Temporal harnesses first.
- **3C-H Catalog ownership → OpenMetadata** — blocked on operator action 7 (live endpoint evidence); submission boundary already shipped (#127).

**Local state notes**

- Operator `.env` predates the OIDC harness vars (stale AUTH0 keys); the isolated ZAP boot used a hermetic generated env file instead — replicate that pattern, do not edit operator secrets.
- Keycloak harness and zap stacks were torn down after verification; `.local/zap/` test secrets were deleted. Re-running the boot requires `./scripts/setup-local-keycloak.sh` again.
- `gh` API calls intermittently stall — wrap with `timeout -k 3` and redirect to a file. The `secrets` CI job wedged once; rerun via `gh api -X POST repos/keniz01/orqestra/actions/jobs/<id>/rerun`.
- When mypy counts look wrong after edits, `rm -rf .mypy_cache` (stale-cache artifacts observed twice).

## Wave 3 objective

Complete the plan's remaining phases: cut production workflow execution over
to Temporal and delete the custom workflow engine (Phase 5 / deferred
workstream G), delete deployment and dependency dead weight (Phase 9) —
including the SQLite/in-memory authority paths tracked under exception #73 —
finish container hardening on the main stack, and activate the two deferred
verification gates (Python type checking, OWASP ZAP). Ownership of the
semantic catalog transfers to the provisioned OpenMetadata deployment.

Wave 3 must preserve these invariants (carried from Wave 2, plus new):

- no request or model chooses a tenant, physical target, credential, role, or
  policy;
- PostgreSQL remains the governed source of tenant isolation and read-only
  enforcement;
- connector credentials resolve only through the server-owned secret manager;
- connector network access is explicitly allowlisted and denied by default;
- immutable audit delivery remains fail-closed;
- compatibility code is retained until replacement, backfill, replay, and
  rollback evidence is complete;
- **no SQLite or in-memory authority path remains in production packaging**
  (test fixtures, explicitly marked, are the only survivors);
- **every production container runs hardened** (read-only filesystem where
  feasible, dropped capabilities, `no-new-privileges`, non-root, internal-only
  networking, digest-pinned images).

## Dependency-ordered workstreams

### Wave 3A: parallel foundations

These workstreams can proceed in parallel from the Wave 2 baseline.

#### A. Container hardening completion

**Scope**

- complete the main stack (`docker-compose.yml`): most services already carry
  `read_only`, `cap_drop`, and `security_opt`; postgres lacked
  `cap_drop`/`security_opt` and its socket-dir tmpfs was root-owned (boot
  failure), and redis ran as root, defeating its `cap_drop` on the data
  volume — fix both, with non-root execution;
- grant writable paths explicitly (uid/gid-scoped tmpfs or volumes) where a
  service legitimately writes; keep the control service non-root (already
  true in `Dockerfile.control`);
- extend the deployment-pinning guard (`tests/integration/test_deployment_pins.py`)
  so every main-stack service must declare the hardening directives in CI.

**Primary references**

- `docker-compose.yml`, `Dockerfile.control`, `Dockerfile.web`
- `scripts/validate-compose.sh`
- `tests/integration/test_deployment_pins.py`

**Exit criteria**

- every production service declares read-only filesystem (or a documented,
  explicit writable exception), dropped capabilities, and
  `no-new-privileges`;
- `validate-compose.sh` and the drift guard fail when a directive disappears;
- services still pass staging smoke checks (`/healthz`, `/readyz`).

#### B. Dependency dead-weight pruning

**Scope**

- remove runtime dependencies with no production importer — confirmed first
  candidate: `pyjwt` (zero importing files in `packages/` and `apps/`;
  present in `pyproject.toml`, `Dockerfile.control`, and CI install lines);
- audit every remaining dependency against actual imports (authlib, redis,
  temporalio, boto3, cryptography, psycopg, sqlglot, uvicorn all have live
  importers today) and prune by evidence, not assumption;
- remove compose services/profiles that exist only for retired paths.

**Primary references**

- `pyproject.toml`, `Dockerfile.control`, `.github/workflows/ci.yml`
- `tests/integration/test_deployment_pins.py` (parity guard must stay green)

**Exit criteria**

- `pyproject.toml` and `Dockerfile.control` contain only imported
  dependencies; `pip-audit` stays clean;
- removal is proven by import search, never by guess.

#### C. Type-checking baseline and gate

**Scope**

- choose the checker (mypy is the default expectation), configure it
  incrementally per package with `strict` only where the baseline is clean;
- fix findings module by module (expect legacy typing debt in orchestrator
  and reliability code that workstream E may delete — sequence accordingly);
- add the deterministic command to `ci.yml` as a required job once the
  baseline is clean, and list it in the wave2-operations gate table.

**Primary references**

- `.github/workflows/ci.yml` (python-lint job is the pattern to mirror)
- `docs/security-hardening-wave2-operations.md` (verification gates)

**Exit criteria**

- one deterministic type-check command, clean on the agreed scope, enforced
  in CI;
- scope exclusions are explicit configuration, not blanket ignores.

### Wave 3B: dependent migrations

Start these only after the relevant Wave 3A exit criteria and the operator
evidence noted below exist.

#### D. Temporal production cutover

Depends on operator action 6 (provisioned namespace, worker identity,
TLS/auth, persistence/backup) and workstream A of Wave 2 evidence.

- dual-run/shadow verification tooling: wire `shadow_verify` plus outcome
  metrics into a bounded migration window with one authoritative result path
  (legacy caller stays authoritative until the switch);
- switch production callers (`control_api` wiring) to
  `start_governed_read_workflow` behind explicit configuration, with the
  legacy path retained as the bounded rollback route;
- verify historical state: replay exported subsets (export preflight manifest
  + checksums) through the Temporal path and compare against legacy outcomes;
- rehearse rollback (config flip back to legacy) before declaring cutover.

**Primary references**

- `docs/temporal-migration-design.md`
- `packages/temporal_workflows/` (contracts, activities, client, shadow)
- `packages/workflow_reliability/workflow_reliability/export.py`
- `docs/security-hardening-wave2-operations.md` action 6

**Exit criteria**

- production workflows execute on Temporal with retry, timeout, cancellation,
  replay, and idempotency evidence recorded against the provisioned namespace;
- shadow reports show zero unexplained divergence over the window;
- rollback rehearsal recorded.

#### E. Custom workflow engine removal (deferred Wave 2 G)

Depends on **D** evidence. Do not start before cutover is verified.

- delete custom lease/idempotency/cancellation/checkpoint/report code in
  `packages/workflow_reliability/` and the orchestrator state machine in
  `packages/governed_orchestrator/` that Temporal replaces;
- drop `workflow_leases`, `workflow_idempotency`, `workflow_cancellations`,
  and `workflow_checkpoints` via a new migration after export/retention
  verification;
- retain only tenant-scoped business/audit repositories in
  `governed_orchestrator` PostgreSQL stores;
- update the security baseline inventory, exception register, and baseline
  checks in the same reviewed unit as the deletion.

**Exit criteria**

- legacy tables and reliability code are gone; the full test suite passes on
  the Temporal path, including replay/idempotency/cancellation tests;
- audit references for export, cutover, rollback rehearsal, and removal are
  recorded.

### Wave 3C: removal and verification completion

#### F. SQLite/in-memory authority removal (Phase 9, exception #73)

Depends on **E** (test suites migrate to PostgreSQL/Temporal harnesses as the
authority paths they exercised are deleted).

- delete SQLite adapters (`packages/**/sqlite_*.py`) and in-memory authority
  stores from production packages;
- migrate affected unit tests to the PostgreSQL test harness (live jobs) or
  Temporal time-skipping environment; retain only explicitly marked fixtures
  where a pure-Python double is genuinely required;
- close exception-register entry #73 with evidence.

**Exit criteria**

- no `sqlite_*.py` or in-memory authority store remains under `packages/`
  outside explicitly marked test fixtures;
- exception #73 closed; baseline inventory updated.

#### G. OWASP ZAP gate

Depends on an isolated test deployment with non-production credentials
(wave2-operations prerequisite; never staging or production).

- define a ZAP baseline-scan profile against the isolated stack (compose
  profile with test IdP/tenants) as one deterministic command;
- run it in CI (scheduled or on-demand job that boots the isolated stack)
  with findings fixed or registered with owner/expiry.

**Exit criteria**

- ZAP runs deterministically against the isolated deployment in CI;
- alerts are fixed or recorded in the exception register.

#### H. Semantic catalog ownership transfer

Depends on operator action 7 (provisioned OpenMetadata) and workstream D of
Wave 2 (submission boundary).

- sync catalog classification/lineage/retention metadata to OpenMetadata
  through the audited submission client (`governance.submission`);
- move ownership (source of truth for catalog provenance/freshness) per the
  plan's refactor inventory, retaining local adapters only.

**Exit criteria**

- OpenMetadata holds verified classification/lineage records for the
  provisioned tenants; failed submissions are audited and fail closed;
- ownership transfer recorded with tenant-scoped evidence.

## Delivery rules

Use one branch per coherent change. Keep commits small, push only through a
pull request, run focused tests before opening the PR, and merge only after
all required CI checks pass. Do not combine migration/removal changes with
their prerequisite implementation unless the replacement and rollback
evidence are in the same reviewed unit. Removal workstreams (E, F) must not
start before their cutover evidence exists.

## Validation checklist

```bash
./.venv/bin/pytest -q
./.venv/bin/ruff check --select F packages tests
./.venv/bin/mypy packages/*/
./.venv/bin/pip-audit --skip-editable
./scripts/validate-compose.sh
./scripts/validate-wave2-compose.sh
./scripts/check-security-baseline.sh
./scripts/test-opa.sh
./scripts/test-live-postgres.sh
git diff --check
git status --short --branch
```

The type-check command (workstream C, #136) is in the checklist above. The
ZAP gate (workstream G, #137–#142, verified by run 48949063959) is not a
plain local command: it runs as the `zap-baseline` workflow (weekly +
manual dispatch) against an isolated stack — `./scripts/run-zap-baseline.sh`
with the workflow's generated-credential environment; see
`.github/workflows/zap-baseline.yml`.

## Handoff risks

- Temporal cutover can duplicate or lose work if idempotency keys and
  historical ownership are not verified before switching callers; the legacy
  path stays authoritative until D evidence is recorded.
- Deleting SQLite/in-memory stores breaks a large volume of unit tests;
  sequence F after E and migrate suites to the PG/Temporal harnesses rather
  than weakening assertions.
- Type-checking debt may be concentrated in code workstream E deletes;
  baseline C against the post-E tree where overlap is significant.
- Container hardening (read-only filesystems) can break services that write
  at runtime (PostgreSQL data dirs, OPA bundles); grant explicit writable
  paths and prove with staging smoke checks.
- ZAP against anything but an isolated deployment with non-production
  credentials is prohibited.

## Wave 3 definition of done

Wave 3 is complete when production workflow execution runs on Temporal with
the custom engine and its tables deleted, SQLite/in-memory authority paths
are gone from production packages (exception #73 closed), container
hardening is enforced on the main stack, unused dependencies are pruned,
type-checking and OWASP ZAP gates are active, catalog ownership has
transferred to OpenMetadata, and every retired path has removal evidence.
