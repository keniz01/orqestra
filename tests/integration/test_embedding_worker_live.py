from __future__ import annotations

import os
import socket
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from execution_kernel import Principal
from memory_service import (
    EmbeddingJobWorker,
    MemoryClassification,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    OllamaEmbeddingProvider,
    PostgresMemoryStore,
    RetentionClass,
)


pytestmark = pytest.mark.live


def _dsn() -> str:
    value = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not value:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    return value


def _ollama_provider() -> OllamaEmbeddingProvider:
    endpoint = os.environ.get(
        "ORQESTRA_EMBEDDING_ENDPOINT", "http://localhost:11434/v1/embeddings"
    )
    parsed = urlsplit(endpoint)
    host = parsed.hostname or "localhost"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=1):
            pass
    except OSError:
        pytest.skip("Ollama is not running for the live embedding-worker test.")
    return OllamaEmbeddingProvider(endpoint=endpoint)


class _Events:
    def __init__(self) -> None:
        self.events = []

    def append(self, event) -> None:
        self.events.append(event)


def test_memory_write_embedding_job_worker_and_vector_retrieval():
    dsn = _dsn()
    provider = _ollama_provider()
    principal = Principal(
        user_id="worker-user", org_id="org-1", roles=frozenset({"admin"})
    )
    content = f"Quarterly revenue is reviewed monthly ({uuid4()})."
    store = PostgresMemoryStore(dsn)
    record = store.write(
        principal,
        MemoryRecord(
            org_id=principal.org_id,
            scope=MemoryScope.TENANT,
            scope_id=principal.org_id,
            content=content,
            classification=MemoryClassification.INTERNAL,
            retention=MemoryRetention(RetentionClass.STANDARD),
            provenance=MemoryProvenance(
                "live-test", "embedding-worker", principal.user_id, "prove worker path"
            ),
        ),
    )
    events = _Events()
    worker = EmbeddingJobWorker(
        dsn, provider, audit_sink=events, worker_id="live-worker"
    )

    processed = worker.drain(principal.org_id)

    assert processed >= 1
    assert any(
        event.event_type == "embedding.job.completed" for event in events.events
    )
    results = store.retrieve_similar(
        principal,
        provider.embed(content),
        scope_id=principal.org_id,
        limit=10,
    )
    assert results
    assert results[0].memory_id == record.memory_id
