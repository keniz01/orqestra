"""PostgreSQL and pgvector-backed semantic catalog persistence."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from datetime import datetime, timezone

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from execution_kernel import Principal, set_tenant_context

from .catalog import CatalogPolicy, CatalogScopeError
from .models import Classification, DataSourceMetadata
from .repository import _deserialize_source, _require_write_scope, _serialize_source
from .retrieval import EmbeddingProvider
from .semantic_models import (
    BusinessMetric,
    LineageEdge,
    SemanticEntity,
    SemanticRelationship,
)
from .semantic_repository import (
    _entity_from_json,
    _fact_json,
    _lineage_from_json,
    _metric_from_json,
    _relationship_from_json,
)


def _vector_literal(values: Sequence[float], dimensions: int = 1536) -> str:
    if len(values) != dimensions:
        raise ValueError(f"embedding must contain exactly {dimensions} values")
    normalized = []
    for value in values:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("embedding values must be finite")
        normalized.append(repr(number))
    return f"[{','.join(normalized)}]"


def _json_text(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def _timestamp(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timestamp must include timezone information")
    return value.astimezone(timezone.utc)


class PostgresSemanticCatalog:
    """Durable tenant-scoped catalog source repository."""

    def __init__(
        self,
        dsn: str,
        *,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        if not dsn.strip():
            raise ValueError("dsn must be a non-empty string")
        self._dsn = dsn
        self._embedding_provider = embedding_provider

    def _connect(self):
        return psycopg.connect(self._dsn, row_factory=dict_row)

    def upsert(self, principal: Principal, source: DataSourceMetadata) -> None:
        _require_write_scope(principal, source)
        now = datetime.now(timezone.utc)
        embedding_text = f"{source.name}\n{source.description}\n{_serialize_source(source)}"
        provider = self._embedding_provider
        if provider is None:
            embedding = None
            embedding_model = "qwen3-embedding:4b"
            embedding_dimensions = 1536
            embedding_status = "pending"
        else:
            embedding_dimensions = getattr(provider, "dimensions", 1536)
            if embedding_dimensions != 1536:
                raise ValueError("embedding provider must produce 1536-dimensional vectors")
            embedding = _vector_literal(provider.embed(embedding_text), embedding_dimensions)
            embedding_model = getattr(provider, "model", "qwen3-embedding:4b")
            embedding_status = "ready"
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            connection.execute(
                """
                INSERT INTO catalog_sources (
                    org_id, source_id, metadata_json, classification,
                    created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (org_id, source_id) DO UPDATE SET
                    metadata_json = EXCLUDED.metadata_json,
                    classification = EXCLUDED.classification,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    principal.org_id,
                    source.source_id,
                    Jsonb(json.loads(_serialize_source(source))),
                    int(source.classification),
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO catalog_embeddings (
                    org_id, object_type, object_id, text, classification,
                    embedding_model, embedding_dimensions, embedding_status,
                    embedding, updated_at
                ) VALUES (%s, 'source', %s, %s, %s, %s, %s, %s, %s::vector, %s)
                ON CONFLICT (org_id, object_type, object_id) DO UPDATE SET
                    text = EXCLUDED.text,
                    classification = EXCLUDED.classification,
                    embedding_model = EXCLUDED.embedding_model,
                    embedding_dimensions = EXCLUDED.embedding_dimensions,
                    embedding_status = EXCLUDED.embedding_status,
                    embedding = EXCLUDED.embedding,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    principal.org_id,
                    source.source_id,
                    embedding_text,
                    int(source.classification),
                    embedding_model,
                    embedding_dimensions,
                    embedding_status,
                    embedding,
                    now,
                ),
            )
            if embedding_status == "pending":
                connection.execute(
                    """
                    INSERT INTO embedding_jobs (
                        org_id, object_type, object_id, model, dimensions,
                        status, created_at, updated_at
                    ) VALUES (%s, 'catalog_source', %s, %s,
                              %s, 'pending', %s, %s)
                    ON CONFLICT (org_id, object_type, object_id, model)
                    DO UPDATE SET
                        dimensions = EXCLUDED.dimensions,
                        status = 'pending',
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        source.tenant_id,
                        source.source_id,
                        embedding_model,
                        embedding_dimensions,
                        now,
                        now,
                    ),
                )

    def read(
        self,
        principal: Principal,
        policy: CatalogPolicy | None = None,
    ) -> tuple[DataSourceMetadata, ...]:
        active_policy = policy or CatalogPolicy()
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            rows = connection.execute(
                """
                SELECT metadata_json
                FROM catalog_sources
                WHERE org_id = %s
                ORDER BY source_id
                """,
                (principal.org_id,),
            ).fetchall()
        sources = (
            _deserialize_source(_json_text(row["metadata_json"]))
            for row in rows
        )
        return tuple(
            self._filter_source(source, active_policy)
            for source in sources
            if active_policy.allows_source(source)
        )

    def get_source(
        self,
        principal: Principal,
        source_id: str,
        policy: CatalogPolicy | None = None,
    ) -> DataSourceMetadata:
        active_policy = policy or CatalogPolicy()
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            row = connection.execute(
                """
                SELECT metadata_json
                FROM catalog_sources
                WHERE org_id = %s AND source_id = %s
                """,
                (principal.org_id, source_id),
            ).fetchone()
        if row is None:
            # Preserve the repository contract: an existing source owned by
            # another tenant is a scope error, not a missing-source leak.
            with self._connect() as connection:
                set_tenant_context(connection, principal.org_id)
                other = connection.execute(
                    "SELECT 1 FROM catalog_sources WHERE source_id = %s",
                    (source_id,),
                ).fetchone()
            if other is not None:
                raise CatalogScopeError("source is not available to this tenant")
            raise KeyError(source_id)
        source = _deserialize_source(_json_text(row["metadata_json"]))
        if not active_policy.allows_source(source):
            raise CatalogScopeError("source is not available under this policy")
        return self._filter_source(source, active_policy)

    @staticmethod
    def _filter_source(
        source: DataSourceMetadata,
        policy: CatalogPolicy,
    ) -> DataSourceMetadata:
        tables = tuple(
            table.__class__(
                tenant_id=table.tenant_id,
                source_id=table.source_id,
                table_id=table.table_id,
                name=table.name,
                classification=table.classification,
                description=table.description,
                provenance=table.provenance,
                freshness=table.freshness,
                columns=tuple(
                    column
                    for column in table.columns
                    if policy.allows_column(column)
                ),
            )
            for table in source.tables
            if policy.allows_table(table)
        )
        visible_tables = {table.table_id: table for table in tables}
        relationships = tuple(
            relationship
            for relationship in source.relationships
            if relationship.from_table_id in visible_tables
            and relationship.to_table_id in visible_tables
            and relationship.from_column
            in {column.name for column in visible_tables[relationship.from_table_id].columns}
            and relationship.to_column
            in {column.name for column in visible_tables[relationship.to_table_id].columns}
        )
        return source.__class__(
            tenant_id=source.tenant_id,
            source_id=source.source_id,
            name=source.name,
            kind=source.kind,
            classification=source.classification,
            description=source.description,
            provenance=source.provenance,
            freshness=source.freshness,
            tables=tables,
            relationships=relationships,
        )


class PostgresSemanticFacts:
    """Durable tenant-scoped semantic fact repository."""

    def __init__(self, dsn: str) -> None:
        if not dsn.strip():
            raise ValueError("dsn must be a non-empty string")
        self._dsn = dsn

    def _connect(self):
        return psycopg.connect(self._dsn, row_factory=dict_row)

    def _put(
        self,
        principal: Principal,
        value: object,
        fact_type: str,
        fact_id: str,
    ) -> None:
        tenant_id = str(getattr(value, "tenant_id"))
        if tenant_id != principal.org_id:
            raise CatalogScopeError("semantic fact belongs to another tenant")
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            connection.execute(
                """
                INSERT INTO semantic_facts (
                    org_id, fact_type, fact_id, classification, fact_json,
                    created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (org_id, fact_type, fact_id) DO UPDATE SET
                    classification = EXCLUDED.classification,
                    fact_json = EXCLUDED.fact_json,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    tenant_id,
                    fact_type,
                    fact_id,
                    int(getattr(value, "classification")),
                    Jsonb(json.loads(_fact_json(value))),
                    now,
                    now,
                ),
            )

    def put_entity(self, principal: Principal, value: SemanticEntity) -> None:
        self._put(principal, value, "entity", value.entity_id)

    def put_relationship(
        self,
        principal: Principal,
        value: SemanticRelationship,
    ) -> None:
        self._put(principal, value, "relationship", value.relationship_id)

    def put_metric(self, principal: Principal, value: BusinessMetric) -> None:
        self._put(principal, value, "metric", value.metric_id)

    def put_lineage(self, principal: Principal, value: LineageEdge) -> None:
        self._put(principal, value, "lineage", value.lineage_id)

    def _read(
        self,
        principal: Principal,
        fact_type: str,
        parser,
        policy: CatalogPolicy | None,
    ):
        active_policy = policy or CatalogPolicy()
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            rows = connection.execute(
                """
                SELECT fact_json
                FROM semantic_facts
                WHERE org_id = %s AND fact_type = %s
                ORDER BY fact_id
                """,
                (principal.org_id, fact_type),
            ).fetchall()
        return tuple(
            value
            for value in (
                parser(_json_text(row["fact_json"])) for row in rows
            )
            if value.tenant_id == principal.org_id
            and value.classification <= active_policy.max_classification
        )

    def read_entities(
        self,
        principal: Principal,
        policy: CatalogPolicy | None = None,
    ) -> tuple[SemanticEntity, ...]:
        return self._read(principal, "entity", _entity_from_json, policy)

    def read_relationships(
        self,
        principal: Principal,
        policy: CatalogPolicy | None = None,
    ) -> tuple[SemanticRelationship, ...]:
        return self._read(principal, "relationship", _relationship_from_json, policy)

    def read_metrics(
        self,
        principal: Principal,
        policy: CatalogPolicy | None = None,
    ) -> tuple[BusinessMetric, ...]:
        return self._read(principal, "metric", _metric_from_json, policy)

    def read_lineage(
        self,
        principal: Principal,
        policy: CatalogPolicy | None = None,
    ) -> tuple[LineageEdge, ...]:
        return self._read(principal, "lineage", _lineage_from_json, policy)


class PostgresCatalogEmbeddingIndex:
    """Tenant-scoped pgvector index for catalog text."""

    def __init__(self, dsn: str, provider: EmbeddingProvider) -> None:
        if not dsn.strip():
            raise ValueError("dsn must be a non-empty string")
        if getattr(provider, "dimensions", 1536) != 1536:
            raise ValueError("embedding provider must produce 1536-dimensional vectors")
        self._dsn = dsn
        self._provider = provider

    def _connect(self):
        return psycopg.connect(self._dsn, row_factory=dict_row)

    def index(
        self,
        principal: Principal,
        object_id: str,
        text: str,
        classification: Classification = Classification.INTERNAL,
        *,
        object_type: str = "fact",
    ) -> None:
        if not object_id.strip() or not text.strip():
            raise ValueError("object_id and text must not be empty")
        vector = _vector_literal(self._provider.embed(text))
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            connection.execute(
                """
                INSERT INTO catalog_embeddings (
                    org_id, object_type, object_id, text, classification,
                    embedding_model, embedding_dimensions, embedding_status,
                    embedding, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, 1536, 'ready', %s::vector, %s)
                ON CONFLICT (org_id, object_type, object_id) DO UPDATE SET
                    text = EXCLUDED.text,
                    classification = EXCLUDED.classification,
                    embedding_model = EXCLUDED.embedding_model,
                    embedding_dimensions = EXCLUDED.embedding_dimensions,
                    embedding_status = EXCLUDED.embedding_status,
                    embedding = EXCLUDED.embedding,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    principal.org_id,
                    object_type,
                    object_id,
                    text.strip(),
                    int(classification),
                    getattr(self._provider, "model", "qwen3-embedding:4b"),
                    vector,
                    now,
                ),
            )

    def search(
        self,
        principal: Principal,
        query: str,
        *,
        policy: CatalogPolicy | None = None,
        limit: int = 10,
    ) -> tuple[tuple[str, float, str], ...]:
        if not query.strip():
            raise ValueError("query must not be empty")
        if limit < 1:
            raise ValueError("limit must be positive")
        active_policy = policy or CatalogPolicy()
        vector = _vector_literal(self._provider.embed(query))
        with self._connect() as connection:
            set_tenant_context(connection, principal.org_id)
            rows = connection.execute(
                """
                SELECT object_id, text,
                       1 - (embedding <=> %s::vector) AS similarity
                FROM catalog_embeddings
                WHERE org_id = %s
                  AND embedding_status = 'ready'
                  AND classification <= %s
                ORDER BY embedding <=> %s::vector
                LIMIT %s
                """,
                (
                    vector,
                    principal.org_id,
                    int(active_policy.max_classification),
                    vector,
                    limit,
                ),
            ).fetchall()
        return tuple(
            (str(row["object_id"]), float(row["similarity"]), str(row["text"]))
            for row in rows
        )
