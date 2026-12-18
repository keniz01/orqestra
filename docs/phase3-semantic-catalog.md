# Phase 3: Semantic Catalog Foundation

**Status:** Repository slice complete
**As of:** 2026-12-18

The semantic catalog is a tenant-scoped metadata boundary, not a connector or
retrieval implementation. Its typed contracts describe data sources, tables,
columns, classification, freshness expectations, and provenance.

`PostgresSemanticCatalog` and `PostgresSemanticFacts` are the authority for
this phase, with production adapters in the control PostgreSQL database.
Catalog embeddings use pgvector
with the 1536-dimensional embedding contract (Ollama `qwen3-embedding:4b` by
default), and metadata
updates enqueue durable embedding jobs.
`MetadataIngestionService` is the connector-neutral ingestion boundary. A read
is always scoped from the trusted `Principal.org_id`; a
`CatalogPolicy` then filters source, table, and column metadata by classification
and optional source allowlist. Records from another tenant are never returned,
even when identifiers overlap.

Semantic entities, relationships, business metrics, lineage, quality metadata,
and tenant-filtered retrieval are exposed through separate contracts. Ingestion
requires provenance on every source fact and can append a safe
`catalog.ingested` governance event containing identifiers only. Adapters must
preserve the same tenant and policy-filtering contract before metadata reaches
an agent or execution planner. Catalog writes additionally require a trusted
`Principal`: the principal's organization must equal the source organization,
`app.org_id` is set from the trusted principal (never request data), and
cross-tenant writes fail before a persistence connection is opened.

The Phase 3 exit proof combines durable ingestion, governance provenance,
classification-filtered retrieval, and bounded context assembly. The proof
asserts that a principal receives no records from another tenant and no facts
above the requested classification.
