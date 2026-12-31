# Orqestra documentation index

**Status:** Canonical documentation index
**Decision gate:** Phase 5 product-depth and production-acceptance work
**Last reviewed:** 2026-12-23
**Baseline:** external reference repository `secure-db-access-gateway`
(commit `c1345bab06b7c89062b6484e262dc5df1557dd79`, not part of this
repository's history)

This is the entry point for all repository documentation. The initial
architecture and invariants are approved; implementation proceeds through the
phased roadmap.

## Architecture set

1. [Existing architecture assessment](ai-native-platform-assessment.md)
2. [Target AI-native architecture](ai-native-platform-architecture.md)
3. [Capability mapping](ai-native-capability-map.md)
4. [Proposed repository structure](ai-native-repository-structure.md)
5. [Phased implementation roadmap](ai-native-roadmap.md)
6. [Approved architecture decision record](architecture-decision-record.md)
7. [Commercial product vision](commercial-product-vision.md)
8. [Commercial roadmap v2](commercial-roadmap-v2.md)
9. [Product naming candidates](product-naming-candidates.md)
10. [Immediate commercial cleanup](immediate-commercial-cleanup.md)
11. [Documentation consolidation and naming plan](documentation-consolidation-plan.md)

The approved identity, connector, model, approval, classification, retention,
audit, and autonomy decisions are recorded in
[`architecture-decision-record.md`](architecture-decision-record.md).
Commercial positioning, product boundaries, target market, and validation
gates are recorded in
[`commercial-product-vision.md`](commercial-product-vision.md) and
[`commercial-roadmap-v2.md`](commercial-roadmap-v2.md).

## Phase slice records

1. [Execution kernel foundation](phase1-execution-kernel.md)
2. [Control-plane foundations (task state, approvals, ledger, memory)](phase2-control-plane.md)
3. [Semantic catalog foundation](phase3-semantic-catalog.md)
4. [Read workflow contracts](phase4-read-workflows.md)
5. [Product experience](phase5-product-experience.md)
6. [Enterprise and operational maturity](phase6-enterprise-maturity.md)
7. [Audit evidence](phase6-audit-evidence.md)
8. [Data-governance hardening](phase7-data-governance.md)

Planning: [product requirements for the next session](product-requirements-next-session.md).

Note: `phaseN-*` names for phases 1–4 follow the AI-native roadmap; the
`phase7` slice belongs to the security-hardening plan's phase numbering (see
[`security-hardening-plan.md`](security-hardening-plan.md)).

## Security hardening program

- [Plan of record (phases 0–9)](security-hardening-plan.md)
- [Operator checklist, verification gates, acceptance](security-hardening-wave2-operations.md)
- [Current status](security-hardening-wave3-status.md)
- [Runtime security baseline inventory](security-baseline-inventory.md)
- [Security exception register](security-exception-register.md)
- [Tenant isolation inventory](tenant-isolation-inventory.md)
- [Archive and legal hold](ARCHIVE_AND_LEGAL_HOLD.md)
- [Network egress allowlist](network-egress-allowlist.md)
- [Security sign-off packet](security-signoff.md)

Superseded handoff/status snapshots are retained under
[`archive/README.md`](archive/README.md).

## Maintenance policy

Not every document in `docs/` is a current plan. Maintain these as the
canonical operational and architectural sources:

- this index, the architecture decision record, roadmap, phase records, and
  current product follow-up;
- the security plan, current status, operator checklist, sign-off packet, and
  security inventories/registers;
- deployment, operational-control, staging, connector/network, archive/legal
  hold, and durable-repository references.

The files under `docs/archive/` are immutable historical snapshots and should
not be used for current decisions. Design or migration records that describe a
completed transition may remain for traceability, but should be moved to the
archive when their current operational guidance is fully represented by a
living document. `scripts/check-docs.sh` intentionally requires active
documents to remain reachable from this index.

## Deployment and operations

- [Development and delivery workflow](development-workflow.md)
- [Local staging deployment](deployment.md)
- [Operational controls and alert thresholds](operational-controls.md)
- [web01 production-like staging](web01-staging.md)
- [Temporal migration design](temporal-migration-design.md)
- [Durable control-plane repository contracts](durable-control-plane-repositories.md)
- [Dynamic tenant registry implementation plan](dynamic-tenant-registry-plan.md)
- [Evaluation harness](../evals/README.md)

## Non-negotiable design invariant

Agents may reason, plan, retrieve context, and propose actions, but they may
execute only typed, policy-authorized capabilities. No agent receives raw
database credentials or bypasses tenant resolution, policy evaluation, SQL
validation, masking, resource controls, or audit.
