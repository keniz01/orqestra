# Documentation Consolidation and Naming Plan

**Status:** Audit complete; renames and merges not yet executed
**Last reviewed:** 2026-12-24

This plan makes the documentation discoverable without destroying audit
history. A document should remain separate when it is an operational runbook,
an approval/evidence artifact, or a historical record. Similar subject matter
alone is not sufficient reason to merge documents.

## Recommended canonical document groups

### Product and commercial direction

Keep these separate:

- `commercial-product-vision.md` — market, buyer, product boundary, and
  technology direction;
- `commercial-roadmap-v2.md` — commercial phases, validation gates, and
  expansion sequence;
- `product-naming-candidates.md` — candidate product names and clearance
  status;
- `immediate-commercial-cleanup.md` — near-term repository and packaging
  cleanup.

The vision and roadmap overlap intentionally but answer different questions:
what the product is and how it becomes commercially viable.

### Platform architecture

Keep the target architecture and decision record separate:

- target architecture explains the desired system shape;
- the architecture decision record records binding choices and invariants.

The existing assessment and capability map can be consolidated into a single
`platform-baseline-and-transition.md`. The assessment describes what exists;
the capability map describes how it moves to the target. Their separation
currently repeats the same security-kernel and redesign narrative.

The repository-structure document should remain separate because it is a
package and ownership reference rather than a product architecture document.

### Implementation roadmap and phase evidence

Keep the implementation roadmap and phase records separate:

- the roadmap provides sequence and exit criteria;
- phase records provide implementation evidence and limitations.

The phase records are discoverable when named by both phase and subject. The
current `phaseN-*` names are acceptable and should not be merged into one
large status document.

### Security and assurance

Consolidate the active Wave 3 status into the security hardening plan. The
plan already contains phase status, release sequence, and definition of done;
the standalone Wave 3 status repeats that status and its validation summary.
Preserve the old Wave 3 report under `docs/archive/` for traceability.

Keep these separate because they have distinct authority:

- `security-operations-checklist.md` — operator-owned external prerequisites;
- `security-signoff.md` — approval packet and residual risk decision;
- `security-baseline-inventory.md` — runtime control inventory;
- `tenant-isolation-inventory.md` — tenant-boundary evidence;
- `security-exception-register.md` — tracked exceptions and expiry;
- `phase6-audit-evidence.md` — phase-specific audit evidence;
- `audit-archive-and-legal-hold.md` — archive retention and legal-hold
  operations.

### Deployment and operations

Keep local deployment, production-like staging, and specialized controls
separate. They have different prerequisites and ownership:

- local staging runbook;
- production-like staging runbook;
- network egress policy;
- operational controls;
- Temporal migration record;
- durable repository contracts.

The `web01` name should be removed from the public documentation because it is
an environment codename, not a content description.

### Backlog and requirements

Rename `product-requirements-next-session.md` to
`implementation-backlog.md`. It contains current implementation status and
operator boundaries, not a temporary “next session.” Its evidence snapshot
will continue to link to the relevant phase and security documents rather than
copying their full content.

## Proposed content-based filenames

| Current filename | Proposed filename | Priority |
|---|---|---|
| `ai-native-platform-index.md` | `documentation-index.md` | High |
| `ai-native-platform-assessment.md` | `platform-baseline-and-transition.md` after merge | Medium |
| `ai-native-platform-architecture.md` | `platform-architecture.md` | Medium |
| `ai-native-capability-map.md` | merged into `platform-baseline-and-transition.md` | Medium |
| `ai-native-repository-structure.md` | `repository-architecture.md` | Medium |
| `ai-native-roadmap.md` | `platform-implementation-roadmap.md` | Medium |
| `product-requirements-next-session.md` | `implementation-backlog.md` | High |
| `security-hardening-wave2-operations.md` | `security-operations-checklist.md` | High |
| `security-hardening-wave3-status.md` | merged into `security-hardening-plan.md`; archive original | High |
| `deployment.md` | `local-staging-runbook.md` | Medium |
| `web01-staging.md` | `production-like-staging-runbook.md` | High |
| `ARCHIVE_AND_LEGAL_HOLD.md` | `audit-archive-and-legal-hold.md` | Medium |
| `durable-control-plane-repositories.md` | `control-plane-repository-contracts.md` | Low |

## Do not consolidate or rename yet

- `docs/archive/*` — historical evidence and handoff records;
- security sign-off and exception documents — approval authority must remain
  obvious;
- phase records — they are evidence artifacts, not duplicate plans;
- `temporal-migration-design.md` — migration ownership and invariants remain
  useful after cutover;
- specialized operational policies such as network egress.

## Safe execution order

1. Rename `product-requirements-next-session.md`,
   `security-hardening-wave2-operations.md`, and `web01-staging.md`.
2. Rename Compose and script files according to
   [`immediate-commercial-cleanup.md`](immediate-commercial-cleanup.md).
3. Merge the Wave 3 status into the security hardening plan and archive the
   standalone status report.
4. Merge the assessment and capability map after removing repeated sections
   and preserving all capability mappings.
5. Rename the remaining `ai-native-*` files and update the documentation
   checker, README, CI, scripts, and every relative link in one change.

Every step must pass `./scripts/check-docs.sh`, and old paths should retain
redirect or compatibility notes until dependent operator workflows are
updated.
