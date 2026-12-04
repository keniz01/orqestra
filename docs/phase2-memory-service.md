# Phase 2 — Memory service foundation

The memory service stores typed, tenant-scoped records for bounded context
retrieval. Every record carries a scope, classification, retention policy, and
provenance. The reference implementation is in-memory and intentionally has no
embedding or model-provider dependency.

Writes and reads require a trusted `Principal`. The authorization boundary
first requires the principal's organization to match the record; tenant-scoped
records are then available within that organization, while user- and
task-scoped records require the owning principal. Retrieval has an explicit
maximum and excludes expired records.

`PostgresMemoryStore` is the production adapter. It stores records in the
control PostgreSQL database, uses row-level security with transaction-scoped
tenant context, and stores optional 1536-dimensional vectors from the
configured embedding provider (Ollama `qwen3-embedding:4b` by default)
dimensions through pgvector. Writes without an available embedding provider
remain durable and enqueue a tenant-scoped embedding job; retrieval never
returns expired or unauthorized records.

`InMemoryMemoryStore` and `SQLiteMemoryStore` remain contract-test and
local-development implementations only.
