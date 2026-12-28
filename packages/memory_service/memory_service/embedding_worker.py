"""Crash-safe PostgreSQL worker for durable embedding jobs."""

from __future__ import annotations

import argparse
import os
import time
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

import psycopg
from psycopg.rows import dict_row

from execution_kernel import PromptGuardrailViolation, set_tenant_context
from governance import GovernanceEvent


class EmbeddingProvider(Protocol):
    model: str
    dimensions: int

    def embed(self, text: str) -> Sequence[float]:
        ...


class GovernanceEventAppender(Protocol):
    def append(self, event: GovernanceEvent) -> None:
        ...


class EmbeddingJobWorker:
    """Process tenant-scoped embedding jobs with bounded retries."""

    def __init__(
        self,
        dsn: str,
        provider: EmbeddingProvider,
        *,
        audit_sink: GovernanceEventAppender,
        worker_id: str = "embedding-worker",
        max_attempts: int = 3,
        stale_after: timedelta = timedelta(minutes=5),
        max_input_chars: int = 12000,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not dsn.strip():
            raise ValueError("dsn must be a non-empty string")
        if not worker_id.strip():
            raise ValueError("worker_id must be a non-empty string")
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        if stale_after <= timedelta(0):
            raise ValueError("stale_after must be positive")
        if max_input_chars < 1:
            raise ValueError("max_input_chars must be positive")
        if getattr(provider, "dimensions", None) != 1536:
            raise ValueError("embedding provider must produce 1536-dimensional vectors")
        self._dsn = dsn
        self._provider = provider
        self._audit_sink = audit_sink
        self._worker_id = worker_id.strip()
        self._max_attempts = max_attempts
        self._stale_after = stale_after
        self._max_input_chars = max_input_chars
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _connect(self):
        return psycopg.connect(self._dsn, row_factory=dict_row)

    def process_once(self, org_id: str) -> bool:
        """Process one job for ``org_id``; return whether a job was found."""

        if not org_id.strip():
            raise ValueError("org_id must be a non-empty string")
        job, stale_terminal = self._claim(org_id.strip())
        for stale_job in stale_terminal:
            self._mark_source_failed(stale_job)
            self._emit(
                stale_job,
                "embedding.job.failed",
                "failed",
                error_code="RetryLimitExceeded",
            )
        if job is None:
            return False
        self._emit(job, "embedding.job.claimed", "claimed")
        try:
            text = self._source_text(job)
            if not text.strip():
                raise ValueError("embedding source text is empty")
            if len(text) > self._max_input_chars:
                raise ValueError("embedding source text exceeds the input limit")
            if job["model"] != self._provider.model:
                raise ValueError("embedding job model is not supported by the provider")
            if int(job["dimensions"]) != 1536:
                raise ValueError("embedding job dimensions are not supported")
            vector = _vector_literal(
                self._provider.embed(text),
                getattr(self._provider, "dimensions", 0),
            )
            self._complete(job, vector)
        except Exception as exc:
            terminal = isinstance(exc, PromptGuardrailViolation) or (
                int(job["attempts"]) >= self._max_attempts
            )
            self._fail(job, terminal=terminal, error_code=type(exc).__name__)
            self._emit(
                job,
                "embedding.job.failed" if terminal else "embedding.job.retrying",
                "failed" if terminal else "retry",
                error_code=type(exc).__name__,
            )
        else:
            self._emit(job, "embedding.job.completed", "completed")
        return True

    def drain(self, org_id: str, *, max_jobs: int | None = None) -> int:
        """Process pending jobs until the tenant queue is empty or bounded."""

        if max_jobs is not None and max_jobs < 1:
            raise ValueError("max_jobs must be positive when provided")
        processed = 0
        while max_jobs is None or processed < max_jobs:
            if not self.process_once(org_id):
                return processed
            processed += 1
        return processed

    def _claim(
        self,
        org_id: str,
    ) -> tuple[dict[str, Any] | None, tuple[dict[str, Any], ...]]:
        now = self._clock()
        stale_before = now - self._stale_after
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            stale_rows = connection.execute(
                """
                UPDATE embedding_jobs
                SET status = 'failed', updated_at = %s,
                    last_error = 'retry limit exceeded after stale processing'
                WHERE org_id = %s
                  AND status = 'processing'
                  AND updated_at < %s
                  AND attempts >= %s
                RETURNING job_id, org_id, object_type, object_id, model,
                          dimensions, attempts
                """,
                (now, org_id, stale_before, self._max_attempts),
            ).fetchall()
            row = connection.execute(
                """
                WITH candidate AS (
                    SELECT job_id
                    FROM embedding_jobs
                    WHERE org_id = %s
                      AND (
                          status = 'pending'
                          OR (status = 'processing' AND updated_at < %s)
                      )
                      AND attempts < %s
                    ORDER BY created_at, job_id
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                UPDATE embedding_jobs AS jobs
                SET status = 'processing',
                    attempts = jobs.attempts + 1,
                    last_error = NULL,
                    updated_at = %s
                FROM candidate
                WHERE jobs.job_id = candidate.job_id
                RETURNING jobs.job_id, jobs.org_id, jobs.object_type,
                          jobs.object_id, jobs.model, jobs.dimensions,
                          jobs.attempts
                """,
                (org_id, stale_before, self._max_attempts, now),
            ).fetchone()
        return (
            dict(row) if row is not None else None,
            tuple(dict(stale_row) for stale_row in stale_rows),
        )

    def _source_text(self, job: dict[str, Any]) -> str:
        org_id = str(job["org_id"])
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            if job["object_type"] == "memory":
                row = connection.execute(
                    """
                    SELECT content
                    FROM memory_records
                    WHERE org_id = %s AND memory_id = %s
                    """,
                    (org_id, job["object_id"]),
                ).fetchone()
            elif job["object_type"] == "catalog_source":
                row = connection.execute(
                    """
                    SELECT text
                    FROM catalog_embeddings
                    WHERE org_id = %s AND object_type = 'source'
                      AND object_id = %s
                    """,
                    (org_id, job["object_id"]),
                ).fetchone()
            else:
                raise ValueError("embedding job object type is not supported")
        if row is None:
            raise LookupError("embedding source record was not found")
        return str(row["content"] if job["object_type"] == "memory" else row["text"])

    def _complete(self, job: dict[str, Any], vector: str) -> None:
        now = self._clock()
        org_id = str(job["org_id"])
        with self._connect() as connection:
            set_tenant_context(connection, org_id)
            claimed = connection.execute(
                """
                SELECT job_id
                FROM embedding_jobs
                WHERE job_id = %s AND org_id = %s AND status = 'processing'
                FOR UPDATE
                """,
                (job["job_id"], org_id),
            ).fetchone()
            if claimed is None:
                raise RuntimeError("embedding job is no longer owned by this worker")
            if job["object_type"] == "memory":
                updated = connection.execute(
                    """
                    UPDATE memory_records
                    SET embedding_model = %s, embedding_dimensions = 1536,
                        embedding_status = 'ready', embedding = %s::vector,
                        embedding_updated_at = %s
                    WHERE org_id = %s AND memory_id = %s
                    """,
                    (
                        job["model"],
                        vector,
                        now,
                        org_id,
                        job["object_id"],
                    ),
                ).rowcount
            elif job["object_type"] == "catalog_source":
                updated = connection.execute(
                    """
                    UPDATE catalog_embeddings
                    SET embedding_model = %s, embedding_dimensions = 1536,
                        embedding_status = 'ready', embedding = %s::vector,
                        updated_at = %s
                    WHERE org_id = %s AND object_type = 'source'
                      AND object_id = %s
                    """,
                    (
                        job["model"],
                        vector,
                        now,
                        org_id,
                        job["object_id"],
                    ),
                ).rowcount
            else:
                raise ValueError("embedding job object type is not supported")
            if updated != 1:
                raise LookupError("embedding source record was not found")
            completed = connection.execute(
                """
                UPDATE embedding_jobs
                SET status = 'completed', updated_at = %s, last_error = NULL
                WHERE job_id = %s AND org_id = %s AND status = 'processing'
                """,
                (now, job["job_id"], org_id),
            ).rowcount
            if completed != 1:
                raise RuntimeError("embedding job is no longer owned by this worker")

    def _fail(self, job: dict[str, Any], *, terminal: bool, error_code: str) -> None:
        now = self._clock()
        status = "failed" if terminal else "pending"
        with self._connect() as connection:
            set_tenant_context(connection, str(job["org_id"]))
            connection.execute(
                """
                UPDATE embedding_jobs
                SET status = %s, updated_at = %s, last_error = %s
                WHERE job_id = %s AND org_id = %s AND status = 'processing'
                """,
                (
                    status,
                    now,
                    f"{error_code}: embedding provider or source validation failed",
                    job["job_id"],
                    job["org_id"],
                ),
            )
            if job["object_type"] == "memory":
                connection.execute(
                    """
                    UPDATE memory_records
                    SET embedding_status = 'failed'
                    WHERE org_id = %s AND memory_id = %s
                      AND %s = 'failed'
                    """,
                    (job["org_id"], job["object_id"], status),
                )
            elif job["object_type"] == "catalog_source":
                connection.execute(
                    """
                    UPDATE catalog_embeddings
                    SET embedding_status = 'failed'
                    WHERE org_id = %s AND object_type = 'source'
                      AND object_id = %s AND %s = 'failed'
                    """,
                    (job["org_id"], job["object_id"], status),
                )

    def _mark_source_failed(self, job: dict[str, Any]) -> None:
        with self._connect() as connection:
            set_tenant_context(connection, str(job["org_id"]))
            if job["object_type"] == "memory":
                connection.execute(
                    """
                    UPDATE memory_records
                    SET embedding_status = 'failed'
                    WHERE org_id = %s AND memory_id = %s
                    """,
                    (job["org_id"], job["object_id"]),
                )
            elif job["object_type"] == "catalog_source":
                connection.execute(
                    """
                    UPDATE catalog_embeddings
                    SET embedding_status = 'failed'
                    WHERE org_id = %s AND object_type = 'source'
                      AND object_id = %s
                    """,
                    (job["org_id"], job["object_id"]),
                )

    def _emit(
        self,
        job: dict[str, Any],
        event_type: str,
        decision: str,
        **payload: object,
    ) -> None:
        event_payload = {
            "job_id": int(job["job_id"]),
            "object_type": str(job["object_type"]),
            "attempts": int(job["attempts"]),
            **payload,
        }
        self._audit_sink.append(
            GovernanceEvent(
                org_id=str(job["org_id"]),
                event_type=event_type,
                actor_user_id=self._worker_id,
                decision=decision,
                reason="Durable embedding job state transition.",
                payload=event_payload,
            )
        )


def _vector_literal(values: Sequence[float], dimensions: int) -> str:
    import math

    if dimensions != 1536 or len(values) != 1536:
        raise ValueError("embedding must contain exactly 1536 values")
    normalized = []
    for value in values:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("embedding values must be finite")
        normalized.append(repr(number))
    return f"[{','.join(normalized)}]"


def _read_setting(name: str, *, default: str | None = None) -> str:
    file_name = os.getenv(f"{name}_FILE")
    if file_name:
        file_value = Path(file_name).read_text(encoding="utf-8").strip()
        if file_value:
            return file_value
    env_value = os.getenv(name)
    if env_value and env_value.strip():
        return env_value.strip()
    if default is not None:
        return default
    raise ValueError(f"{name} is required")


def _embedding_org_ids(raw: str) -> tuple[str, ...]:
    org_ids = tuple(sorted({item.strip() for item in raw.split(",") if item.strip()}))
    if not org_ids:
        raise ValueError("ORQESTRA_EMBEDDING_ORG_IDS must contain an organization")
    return org_ids


def _embedding_shard(
    org_ids: Iterable[str], *, shard_index: int, shard_count: int
) -> tuple[str, ...]:
    if shard_count < 1:
        raise ValueError("ORQESTRA_EMBEDDING_SHARD_COUNT must be positive")
    if shard_index < 0 or shard_index >= shard_count:
        raise ValueError(
            "ORQESTRA_EMBEDDING_SHARD_INDEX must be within the shard count"
        )
    selected = tuple(
        org_id
        for position, org_id in enumerate(org_ids)
        if position % shard_count == shard_index
    )
    if not selected:
        raise ValueError("embedding shard does not contain an organization")
    return selected


def _round_robin(org_ids: tuple[str, ...], offset: int) -> tuple[str, ...]:
    if not org_ids:
        return ()
    start = offset % len(org_ids)
    return org_ids[start:] + org_ids[:start]


def main() -> None:
    from .openai_embedding import OllamaEmbeddingProvider, OpenAIEmbeddingProvider
    from governed_orchestrator import PostgresControlPlaneStore

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="process one job per tenant")
    args = parser.parse_args()
    dsn = _read_setting("ORQESTRA_CONTROL_DATABASE_DSN")
    org_ids = _embedding_org_ids(
        _read_setting("ORQESTRA_EMBEDDING_ORG_IDS")
    )
    shard_index = int(_read_setting("ORQESTRA_EMBEDDING_SHARD_INDEX", default="0"))
    shard_count = int(_read_setting("ORQESTRA_EMBEDDING_SHARD_COUNT", default="1"))
    org_ids = _embedding_shard(
        org_ids,
        shard_index=shard_index,
        shard_count=shard_count,
    )
    provider_name = _read_setting("ORQESTRA_EMBEDDING_PROVIDER", default="none")
    if provider_name == "ollama":
        provider: EmbeddingProvider = OllamaEmbeddingProvider(
            endpoint=_read_setting(
                "ORQESTRA_EMBEDDING_ENDPOINT",
                default="http://localhost:11434/v1/embeddings",
            ),
            model=_read_setting(
                "ORQESTRA_EMBEDDING_MODEL",
                default="qwen3-embedding:4b",
            ),
            timeout_seconds=float(
                _read_setting("ORQESTRA_EMBEDDING_TIMEOUT", default="30")
            ),
            max_input_chars=int(
                _read_setting("ORQESTRA_EMBEDDING_MAX_INPUT_CHARS", default="12000")
            ),
        )
    elif provider_name == "openai":
        provider = OpenAIEmbeddingProvider(
            _read_setting("ORQESTRA_EMBEDDING_API_KEY"),
            endpoint=_read_setting(
                "ORQESTRA_EMBEDDING_ENDPOINT",
                default="https://api.openai.com/v1/embeddings",
            ),
            timeout_seconds=float(
                _read_setting("ORQESTRA_EMBEDDING_TIMEOUT", default="10")
            ),
            max_input_chars=int(
                _read_setting("ORQESTRA_EMBEDDING_MAX_INPUT_CHARS", default="12000")
            ),
        )
    else:
        raise ValueError("ORQESTRA_EMBEDDING_PROVIDER must be ollama or openai")
    audit_store = PostgresControlPlaneStore(dsn)
    worker = EmbeddingJobWorker(
        dsn,
        provider,
        audit_sink=audit_store,
        max_input_chars=int(
            _read_setting("ORQESTRA_EMBEDDING_MAX_INPUT_CHARS", default="12000")
        ),
    )
    cycle = 0
    while True:
        processed = sum(
            worker.drain(org_id, max_jobs=1)
            for org_id in _round_robin(org_ids, cycle)
        )
        cycle += 1
        if args.once or processed == 0:
            return
        time.sleep(1)


if __name__ == "__main__":
    main()
