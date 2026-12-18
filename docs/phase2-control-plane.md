# Phase 2 — Control-Plane Foundations

**Status:** Implemented; PostgreSQL adapters are the production authority

This phase introduced the first control-plane primitives for autonomous
execution: task state, approval requests, the governance ledger, and the
tenant-scoped memory service. All four are now backed by PostgreSQL with
forced row-level security; no in-memory or SQLite adapter remains in
production packages (Wave 3-F).

## Task and plan state

A tenant-scoped task aggregate with explicit plan steps and
optimistic-concurrency-protected state transitions.

- typed task and plan-step contracts;
- explicit pending, running, approval-waiting, completed, failed, and
  cancelled states;
- tenant and principal ownership checks on every read and transition;
- optimistic version checks to reject stale workers;
- invalid-transition rejection;
- append-only governance events for creation and transitions;
- `PostgresTaskRepository`
  (`packages/governed_orchestrator/.../postgres_store.py`) is the durable
  adapter.

Transition rules:

```text
pending → running | cancelled
running → waiting_approval | completed | failed | cancelled
waiting_approval → running | cancelled
failed → running | cancelled
completed → terminal
cancelled → terminal
```

Workflow execution, retries, and recovery are Temporal-owned
(`docs/temporal-migration-design.md`); task rows remain tenant-scoped
business records.

## Approval plane

Explicit, tenant-scoped approval requests for capabilities that require
human authorization.

- typed pending, approved, rejected, and expired approval states;
- task and capability binding;
- request expiry;
- same-tenant approval enforcement;
- separation of duties: requesters cannot approve themselves;
- optimistic version checks;
- approval validation that matches task and capability;
- execution-kernel enforcement for approval-required capabilities;
- append-only governance events for requests, decisions, and expiry;
- `PostgresApprovalRepository` (`packages/approval_plane/.../postgres_store.py`,
  `migrations/003_approvals.sql`) is the durable adapter.

Approval is an authority grant, not a user-interface event. A production
adapter must persist the same tenant, requester, approver, expiry, version, and
capability invariants, and every approved capability invocation must validate
the approval against its task and capability before execution.

## Governance ledger

A typed, append-only event contract for control-plane state changes. Task and
approval stores emit events through a transport-independent sink; the ledger
provides idempotent append and tenant-scoped reads.

- immutable tenant-scoped governance event contracts;
- idempotent event append by event ID;
- conflict detection when an event ID is reused with different data;
- tenant- and task-scoped event reads;
- task creation and transition events;
- approval creation, decision, and expiry events;
- `PostgresGovernanceLedger`
  (`packages/governed_orchestrator/.../postgres_store.py`) is the durable
  adapter.

Ledger reads remain organization-scoped. Durable adapters must preserve
append-only semantics, event identity, tenant isolation, and idempotency.
Event payloads must contain governance metadata rather than raw credentials or
unrestricted data results.

## Memory service

Typed, tenant-scoped records for bounded context retrieval. Every record
carries a scope, classification, retention policy, and provenance.

Writes and reads require a trusted `Principal`. The authorization boundary
first requires the principal's organization to match the record; tenant-scoped
records are then available within that organization, while user- and
task-scoped records require the owning principal. Retrieval has an explicit
maximum and excludes expired records.

`PostgresMemoryStore` (`packages/memory_service/.../postgres_store.py`) is the
production adapter. It stores records in the control PostgreSQL database,
uses row-level security with transaction-scoped tenant context, and stores
optional 1536-dimensional vectors from the configured embedding provider
(Ollama `qwen3-embedding:4b` by default) through pgvector. Writes without an
available embedding provider remain durable and enqueue a tenant-scoped
embedding job; retrieval never returns expired or unauthorized records.

## Validation

```text
python3 -m pytest -q
```

Live acceptance runs against Docker-backed PostgreSQL via
`./scripts/test-live-postgres.sh`.
