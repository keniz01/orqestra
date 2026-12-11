"""PostgreSQL and pgvector-backed memory persistence."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Protocol

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from execution_kernel import Principal, set_tenant_context

from .models import (
    MemoryAuthorizer,
    MemoryClassification,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    RetentionClass,
)
from .store import MemoryAuthorizationError, MemoryNotFound


class EmbeddingProvider(Protocol):
    model: str
    dimensions: int

    def embed(self, text: str) -> Sequence[float]:
        ...


def _timestamp(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timestamp must include timezone information")
    return value.astimezone(timezone.utc)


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


def _record_from_row(row: dict[str, object]) -> MemoryRecord:
    expires_at = row["expires_at"]
    if expires_at is not None and not isinstance(expires_at, datetime):
        raise ValueError("Memory record expires_at must be a datetime.")
    created_at = row["created_at"]
    if not isinstance(created_at, datetime):
        raise ValueError("Memory record created_at must be a datetime.")
    owner_user_id = row["owner_user_id"]
    if owner_user_id is not None and not isinstance(owner_user_id, str):
        raise ValueError("Memory record owner_user_id must be a string.")
    metadata = row["metadata_json"]
    if not isinstance(metadata, dict):
        raise ValueError("Memory record metadata_json must be an object.")
    return MemoryRecord(
        org_id=str(row["org_id"]),
        scope=MemoryScope(str(row["scope"])),
        scope_id=str(row["scope_id"]),
        content=str(row["content"]),
        classification=MemoryClassification(str(row["classification"])),
        retention=MemoryRetention(
            policy=RetentionClass(str(row["retention_policy"])),
            expires_at=expires_at,
        ),
        provenance=MemoryProvenance(
            source=str(row["provenance_source"]),
            source_id=str(row["provenance_source_id"]),
            recorded_by=str(row["provenance_recorded_by"]),
            reason=str(row["provenance_reason"]),
        ),
        owner_user_id=owner_user_id,
        metadata=metadata,
        memory_id=str(row["memory_id"]),
        created_at=created_at,
    )


class PostgresMemoryStore:
    """Durable tenant-scoped memory store with optional pgvector embeddings."""

    def __init__(
        self,
        dsn: str,
        *,
        authorizer: MemoryAuthorizer | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        max_results: int = 100,
    ) -> None:
        if not dsn.strip():
            raise ValueError("dsn must be a non-empty string")
        if max_results < 1:
            raise ValueError("max_results must be positive")
        self._dsn = dsn
        self._authorizer = authorizer or MemoryAuthorizer()
        self._embedding_provider = embedding_provider
        self._max_results = max_results

    def _connect(self):
        return psycopg.connect(self._dsn, row_factory=dict_row)

    @staticmethod
    def _set_context(connection, org_id: str, scope_id: str) -> None:
        set_tenant_context(connection, org_id)
        connection.execute(
            "SELECT set_config('app.memory_scope_id', %s, true)",
            (scope_id,),
        )

    def _embedding_values(self, record: MemoryRecord) -> tuple[str | None, str, int, str]:
        provider = self._embedding_provider
        if provider is None:
            return None, "qwen3-embedding:4b", 1536, "pending"
        if provider.dimensions != 1536:
            raise ValueError("embedding provider must produce 1536-dimensional vectors")
        vector = _vector_literal(provider.embed(record.content), provider.dimensions)
        return vector, provider.model, provider.dimensions, "ready"

    def write(self, principal: Principal, record: MemoryRecord) -> MemoryRecord:
        if not self._authorizer.can_write(principal, record):
            raise MemoryAuthorizationError("Memory write is not authorized.")
        embedding, model, dimensions, status = self._embedding_values(record)
        with self._connect() as connection:
            self._set_context(connection, principal.org_id, record.scope_id)
            connection.execute(
                """
                INSERT INTO memory_records (
                    memory_id, org_id, scope, scope_id, content, classification,
                    retention_policy, expires_at, provenance_source,
                    provenance_source_id, provenance_recorded_by,
                    provenance_reason, owner_user_id, metadata_json, created_at,
                    embedding_model, embedding_dimensions, embedding_status,
                    embedding, embedding_updated_at
                ) VALUES (
                    %(memory_id)s, %(org_id)s, %(scope)s, %(scope_id)s, %(content)s,
                    %(classification)s, %(retention_policy)s, %(expires_at)s,
                    %(provenance_source)s, %(provenance_source_id)s,
                    %(provenance_recorded_by)s, %(provenance_reason)s,
                    %(owner_user_id)s, %(metadata_json)s, %(created_at)s,
                    %(embedding_model)s, %(embedding_dimensions)s,
                    %(embedding_status)s, %(embedding)s::vector, %(embedding_updated_at)s
                )
                ON CONFLICT (memory_id) DO UPDATE SET
                    org_id = EXCLUDED.org_id,
                    scope = EXCLUDED.scope,
                    scope_id = EXCLUDED.scope_id,
                    content = EXCLUDED.content,
                    classification = EXCLUDED.classification,
                    retention_policy = EXCLUDED.retention_policy,
                    expires_at = EXCLUDED.expires_at,
                    provenance_source = EXCLUDED.provenance_source,
                    provenance_source_id = EXCLUDED.provenance_source_id,
                    provenance_recorded_by = EXCLUDED.provenance_recorded_by,
                    provenance_reason = EXCLUDED.provenance_reason,
                    owner_user_id = EXCLUDED.owner_user_id,
                    metadata_json = EXCLUDED.metadata_json,
                    created_at = EXCLUDED.created_at,
                    embedding_model = EXCLUDED.embedding_model,
                    embedding_dimensions = EXCLUDED.embedding_dimensions,
                    embedding_status = EXCLUDED.embedding_status,
                    embedding = EXCLUDED.embedding,
                    embedding_updated_at = EXCLUDED.embedding_updated_at
                """,
                {
                    "memory_id": record.memory_id,
                    "org_id": record.org_id,
                    "scope": record.scope.value,
                    "scope_id": record.scope_id,
                    "content": record.content,
                    "classification": record.classification.value,
                    "retention_policy": record.retention.policy.value,
                    "expires_at": (
                        _timestamp(record.retention.expires_at)
                        if record.retention.expires_at
                        else None
                    ),
                    "provenance_source": record.provenance.source,
                    "provenance_source_id": record.provenance.source_id,
                    "provenance_recorded_by": record.provenance.recorded_by,
                    "provenance_reason": record.provenance.reason,
                    "owner_user_id": record.owner_user_id,
                    "metadata_json": Jsonb(dict(record.metadata)),
                    "created_at": _timestamp(record.created_at),
                    "embedding_model": model,
                    "embedding_dimensions": dimensions,
                    "embedding_status": status,
                    "embedding": embedding,
                    "embedding_updated_at": datetime.now(timezone.utc)
                    if status == "ready"
                    else None,
                },
            )
            if status == "pending":
                connection.execute(
                    """
                    INSERT INTO embedding_jobs (
                        org_id, object_type, object_id, model, dimensions,
                        status, created_at, updated_at
                    ) VALUES (%s, 'memory', %s, %s, %s, 'pending', %s, %s)
                    ON CONFLICT (org_id, object_type, object_id, model)
                    DO UPDATE SET
                        dimensions = EXCLUDED.dimensions,
                        status = 'pending',
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        record.org_id,
                        record.memory_id,
                        model,
                        dimensions,
                        datetime.now(timezone.utc),
                        datetime.now(timezone.utc),
                    ),
                )
        return record

    def get(self, principal: Principal, memory_id: str, *, scope_id: str) -> MemoryRecord:
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise ValueError("scope_id must be a non-empty string")
        with self._connect() as connection:
            self._set_context(connection, principal.org_id, scope_id)
            row = connection.execute(
                """
                SELECT * FROM memory_records
                WHERE memory_id = %s
                  AND org_id = %s
                  AND scope_id = %s
                  AND (expires_at IS NULL OR expires_at > now())
                """,
                (memory_id, principal.org_id, scope_id),
            ).fetchone()
        if row is None:
            raise MemoryNotFound("Memory record was not found.")
        record = _record_from_row(row)
        if not self._authorizer.can_read(principal, record):
            raise MemoryAuthorizationError("Memory record is not available to this principal.")
        return record

    def retrieve(
        self,
        principal: Principal,
        *,
        scope_id: str,
        scope: MemoryScope | None = None,
        classification: MemoryClassification | None = None,
        limit: int = 10,
    ) -> tuple[MemoryRecord, ...]:
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise ValueError("scope_id must be a non-empty string")
        if limit < 1 or limit > self._max_results:
            raise ValueError(f"limit must be between 1 and {self._max_results}")
        clauses = [
            "(expires_at IS NULL OR expires_at > now())",
            "org_id = %s",
            "scope_id = %s",
        ]
        values: list[object] = [principal.org_id, scope_id]
        if scope is not None:
            clauses.append("scope = %s")
            values.append(scope.value)
        if classification is not None:
            clauses.append("classification = %s")
            values.append(classification.value)
        values.append(limit)
        with self._connect() as connection:
            self._set_context(connection, principal.org_id, scope_id)
            rows = connection.execute(
                f"""
                SELECT * FROM memory_records
                WHERE {' AND '.join(clauses)}
                ORDER BY created_at DESC
                LIMIT %s
                """,
                values,
            ).fetchall()
        return tuple(
            record
            for row in rows
            if self._authorizer.can_read(principal, record := _record_from_row(row))
        )

    def retrieve_similar(
        self,
        principal: Principal,
        query_embedding: Sequence[float],
        *,
        scope_id: str,
        scope: MemoryScope | None = None,
        classification: MemoryClassification | None = None,
        limit: int = 10,
    ) -> tuple[MemoryRecord, ...]:
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise ValueError("scope_id must be a non-empty string")
        if limit < 1 or limit > self._max_results:
            raise ValueError(f"limit must be between 1 and {self._max_results}")
        vector = _vector_literal(query_embedding)
        clauses = [
            "embedding_status = 'ready'",
            "embedding IS NOT NULL",
            "(expires_at IS NULL OR expires_at > now())",
            "org_id = %s",
            "scope_id = %s",
        ]
        values: list[object] = [principal.org_id, scope_id]
        if scope is not None:
            clauses.append("scope = %s")
            values.append(scope.value)
        if classification is not None:
            clauses.append("classification = %s")
            values.append(classification.value)
        values.extend((vector, limit))
        with self._connect() as connection:
            self._set_context(connection, principal.org_id, scope_id)
            rows = connection.execute(
                f"""
                SELECT * FROM memory_records
                WHERE {' AND '.join(clauses)}
                ORDER BY embedding <=> %s::vector
                LIMIT %s
                """,
                values,
            ).fetchall()
        return tuple(
            record
            for row in rows
            if self._authorizer.can_read(principal, record := _record_from_row(row))
        )

    def delete(self, principal: Principal, memory_id: str, *, scope_id: str) -> None:
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise ValueError("scope_id must be a non-empty string")
        with self._connect() as connection:
            self._set_context(connection, principal.org_id, scope_id)
            row = connection.execute(
                """
                SELECT * FROM memory_records
                WHERE memory_id = %s AND org_id = %s AND scope_id = %s
                """,
                (memory_id, principal.org_id, scope_id),
            ).fetchone()
            if row is None:
                raise MemoryNotFound("Memory record was not found.")
            record = _record_from_row(row)
            if not self._authorizer.can_write(principal, record):
                raise MemoryAuthorizationError("Memory delete is not authorized.")
            cursor = connection.execute(
                """
                DELETE FROM memory_records
                WHERE memory_id = %s AND org_id = %s AND scope_id = %s
                """,
                (memory_id, principal.org_id, scope_id),
            )
            if cursor.rowcount != 1:
                raise MemoryNotFound("Memory record was not found.")

    def purge_expired(self, principal: Principal, *, scope_id: str) -> int:
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise ValueError("scope_id must be a non-empty string")
        with self._connect() as connection:
            self._set_context(connection, principal.org_id, scope_id)
            cursor = connection.execute(
                """
                DELETE FROM memory_records
                WHERE org_id = %s
                  AND scope_id = %s
                  AND expires_at IS NOT NULL
                  AND expires_at <= now()
                  AND (scope = 'tenant' OR owner_user_id = %s)
                """,
                (principal.org_id, scope_id, principal.user_id),
            )
            return cursor.rowcount
