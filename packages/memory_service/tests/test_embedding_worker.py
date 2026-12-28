from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from governance import GovernanceEvent
from execution_kernel import PromptGuardrailViolation
from memory_service.embedding_worker import (
    EmbeddingJobWorker,
    _embedding_org_ids,
    _embedding_shard,
    _round_robin,
)


NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)


def test_embedding_tenant_configuration_is_deduplicated_and_shardable():
    org_ids = _embedding_org_ids("org-3, org-1, org-2, org-1")

    assert org_ids == ("org-1", "org-2", "org-3")
    assert _embedding_shard(org_ids, shard_index=0, shard_count=2) == (
        "org-1",
        "org-3",
    )
    assert _embedding_shard(org_ids, shard_index=1, shard_count=2) == ("org-2",)


def test_embedding_scheduler_rotates_tenant_priority_between_cycles():
    org_ids = ("org-1", "org-2", "org-3")

    assert _round_robin(org_ids, 0) == ("org-1", "org-2", "org-3")
    assert _round_robin(org_ids, 1) == ("org-2", "org-3", "org-1")
    assert _round_robin(org_ids, 4) == ("org-2", "org-3", "org-1")


def test_embedding_shard_configuration_rejects_invalid_values():
    with pytest.raises(ValueError, match="must be positive"):
        _embedding_shard(("org-1",), shard_index=0, shard_count=0)
    with pytest.raises(ValueError, match="within the shard count"):
        _embedding_shard(("org-1",), shard_index=2, shard_count=2)
    with pytest.raises(ValueError, match="does not contain an organization"):
        _embedding_shard(("org-1",), shard_index=1, shard_count=2)


def test_embedding_sharding_distributes_one_thousand_tenants_evenly():
    org_ids = _embedding_org_ids(",".join(f"org-{index}" for index in range(1000)))
    shards = [
        _embedding_shard(org_ids, shard_index=index, shard_count=7)
        for index in range(7)
    ]

    assert set().union(*map(set, shards)) == set(org_ids)
    assert sum(map(len, shards)) == 1000
    assert max(map(len, shards)) - min(map(len, shards)) <= 1


class _Result:
    def __init__(self, row=None, rows=(), rowcount=0):
        self._row = row
        self._rows = list(rows)
        self.rowcount = rowcount

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


class _Connection:
    def __init__(self, state):
        self.state = state
        self.org_id = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, query, params=()):
        normalized = " ".join(query.split())
        if normalized.startswith("SELECT set_config"):
            self.org_id = params[0]
            return _Result()
        if normalized.startswith("UPDATE embedding_jobs SET status = 'failed'"):
            now, org_id, stale_before, max_attempts = params
            rows = []
            for job in self.state["jobs"]:
                if (
                    job["org_id"] == org_id
                    and job["status"] == "processing"
                    and job["updated_at"] < stale_before
                    and job["attempts"] >= max_attempts
                ):
                    job["status"] = "failed"
                    job["updated_at"] = now
                    job["last_error"] = "retry limit exceeded after stale processing"
                    rows.append(dict(job))
            return _Result(rows=rows, rowcount=len(rows))
        if normalized.startswith("WITH candidate AS"):
            org_id, stale_before, max_attempts, now = params
            candidates = [
                job
                for job in self.state["jobs"]
                if job["org_id"] == org_id
                and job["attempts"] < max_attempts
                and (
                    job["status"] == "pending"
                    or (
                        job["status"] == "processing"
                        and job["updated_at"] < stale_before
                    )
                )
            ]
            if not candidates:
                return _Result()
            job = sorted(candidates, key=lambda item: (item["created_at"], item["job_id"]))[0]
            job["status"] = "processing"
            job["attempts"] += 1
            job["last_error"] = None
            job["updated_at"] = now
            return _Result(row=dict(job), rowcount=1)
        if normalized.startswith("SELECT content FROM memory_records"):
            org_id, object_id = params
            source = self.state["memory"].get((org_id, object_id))
            return _Result(row={"content": source} if source is not None else None)
        if normalized.startswith("SELECT text FROM catalog_embeddings"):
            org_id, object_id = params
            source = self.state["catalog"].get((org_id, object_id))
            return _Result(row={"text": source} if source is not None else None)
        if normalized.startswith("SELECT job_id FROM embedding_jobs"):
            job_id, org_id = params
            job = next(
                (
                    item
                    for item in self.state["jobs"]
                    if item["job_id"] == job_id
                    and item["org_id"] == org_id
                    and item["status"] == "processing"
                ),
                None,
            )
            return _Result(row={"job_id": job_id} if job else None)
        if normalized.startswith("UPDATE memory_records SET embedding_model"):
            _, vector, updated_at, org_id, object_id = params
            key = (org_id, object_id)
            if key not in self.state["memory"]:
                return _Result(rowcount=0)
            self.state["memory_ready"][key] = (vector, updated_at)
            return _Result(rowcount=1)
        if normalized.startswith("UPDATE catalog_embeddings SET embedding_model"):
            _, vector, updated_at, org_id, object_id = params
            key = (org_id, object_id)
            if key not in self.state["catalog"]:
                return _Result(rowcount=0)
            self.state["catalog_ready"][key] = (vector, updated_at)
            return _Result(rowcount=1)
        if normalized.startswith("UPDATE embedding_jobs SET status = 'completed'"):
            now, job_id, org_id = params
            job = next(
                (
                    item
                    for item in self.state["jobs"]
                    if item["job_id"] == job_id
                    and item["org_id"] == org_id
                    and item["status"] == "processing"
                ),
                None,
            )
            if job is None:
                return _Result(rowcount=0)
            job["status"] = "completed"
            job["updated_at"] = now
            job["last_error"] = None
            return _Result(rowcount=1)
        if normalized.startswith("UPDATE embedding_jobs SET status = %s"):
            status, now, error, job_id, org_id = params
            job = next(
                (
                    item
                    for item in self.state["jobs"]
                    if item["job_id"] == job_id
                    and item["org_id"] == org_id
                    and item["status"] == "processing"
                ),
                None,
            )
            if job is None:
                return _Result(rowcount=0)
            job["status"] = status
            job["updated_at"] = now
            job["last_error"] = error
            return _Result(rowcount=1)
        if normalized.startswith("UPDATE memory_records SET embedding_status"):
            org_id, object_id, *_ = params
            if (org_id, object_id) in self.state["memory"]:
                self.state["memory_failed"].add((org_id, object_id))
            return _Result(rowcount=1)
        if normalized.startswith("UPDATE catalog_embeddings SET embedding_status"):
            org_id, object_id, *_ = params
            if (org_id, object_id) in self.state["catalog"]:
                self.state["catalog_failed"].add((org_id, object_id))
            return _Result(rowcount=1)
        raise AssertionError(f"unhandled SQL: {normalized}")


class _Provider:
    model = "text-embedding-3-small"
    dimensions = 1536

    def __init__(self, *responses):
        self.responses = list(responses)
        self.inputs = []

    def embed(self, text):
        self.inputs.append(text)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _job(*, org_id="org-1", object_type="memory", object_id="memory-1", **overrides):
    value = {
        "job_id": 1,
        "org_id": org_id,
        "object_type": object_type,
        "object_id": object_id,
        "model": "text-embedding-3-small",
        "dimensions": 1536,
        "status": "pending",
        "attempts": 0,
        "last_error": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    value.update(overrides)
    return value


def _state(*jobs, memory=("org-1", "memory-1"), catalog=()):
    return {
        "jobs": list(jobs),
        "memory": {memory: "durable memory"} if memory else {},
        "catalog": {catalog: "catalog text"} if catalog else {},
        "memory_ready": {},
        "catalog_ready": {},
        "memory_failed": set(),
        "catalog_failed": set(),
    }


def _worker(state, provider, events, **kwargs):
    return EmbeddingJobWorker(
        "postgresql://test",
        provider,
        audit_sink=events,
        clock=lambda: NOW,
        **kwargs,
    ), patch(
        "memory_service.embedding_worker.psycopg.connect",
        side_effect=lambda *args, **kwargs: _Connection(state),
    )


def test_worker_completes_memory_job_and_emits_audit_events():
    state = _state(_job())
    events: list[GovernanceEvent] = []
    provider = _Provider([0.25] * 1536)
    worker, connection = _worker(state, provider, events)

    with connection:
        assert worker.process_once("org-1") is True

    assert state["jobs"][0]["status"] == "completed"
    assert state["memory_ready"][("org-1", "memory-1")][0].startswith("[0.25")
    assert [event.event_type for event in events] == [
        "embedding.job.claimed",
        "embedding.job.completed",
    ]
    assert provider.inputs == ["durable memory"]


def test_worker_retries_transient_provider_failure_then_succeeds():
    state = _state(_job())
    events: list[GovernanceEvent] = []
    provider = _Provider(RuntimeError("temporary"), [0.1] * 1536)
    worker, connection = _worker(state, provider, events)

    with connection:
        assert worker.process_once("org-1") is True
        assert state["jobs"][0]["status"] == "pending"
        assert worker.process_once("org-1") is True

    assert state["jobs"][0]["status"] == "completed"
    assert [event.event_type for event in events] == [
        "embedding.job.claimed",
        "embedding.job.retrying",
        "embedding.job.claimed",
        "embedding.job.completed",
    ]


def test_worker_rejects_malformed_provider_vector():
    state = _state(_job())
    events: list[GovernanceEvent] = []
    worker, connection = _worker(state, _Provider([0.1]), events, max_attempts=1)

    with connection:
        assert worker.process_once("org-1") is True

    assert state["jobs"][0]["status"] == "failed"
    assert state["memory_ready"] == {}
    assert events[-1].payload["error_code"] == "ValueError"


def test_worker_marks_terminal_failure_without_recording_provider_details():
    state = _state(_job())
    events: list[GovernanceEvent] = []
    provider = _Provider(RuntimeError("secret source text and api key"), RuntimeError("again"))
    worker, connection = _worker(state, provider, events, max_attempts=2)

    with connection:
        worker.process_once("org-1")
        worker.process_once("org-1")

    assert state["jobs"][0]["status"] == "failed"
    assert "secret" not in state["jobs"][0]["last_error"]
    assert ("org-1", "memory-1") in state["memory_failed"]
    assert events[-1].event_type == "embedding.job.failed"
    assert "secret" not in str(events[-1].payload)


def test_worker_treats_guardrail_violation_as_terminal_on_first_attempt():
    state = _state(_job())
    events: list[GovernanceEvent] = []
    provider = _Provider(PromptGuardrailViolation("denied"))
    worker, connection = _worker(state, provider, events, max_attempts=3)

    with connection:
        assert worker.process_once("org-1") is True

    assert state["jobs"][0]["status"] == "failed"
    assert events[-1].event_type == "embedding.job.failed"
    assert events[-1].payload["error_code"] == "PromptGuardrailViolation"


def test_worker_reclaims_stale_processing_job():
    stale = NOW - timedelta(minutes=10)
    state = _state(_job(status="processing", attempts=1, updated_at=stale))
    events: list[GovernanceEvent] = []
    worker, connection = _worker(state, _Provider([0.2] * 1536), events)

    with connection:
        assert worker.process_once("org-1") is True

    assert state["jobs"][0]["status"] == "completed"
    assert state["jobs"][0]["attempts"] == 2


def test_worker_terminally_reclaims_stale_job_after_retry_limit():
    stale = NOW - timedelta(minutes=10)
    state = _state(_job(status="processing", attempts=2, updated_at=stale))
    events: list[GovernanceEvent] = []
    worker, connection = _worker(state, _Provider(), events, max_attempts=2)

    with connection:
        assert worker.process_once("org-1") is False

    assert state["jobs"][0]["status"] == "failed"
    assert ("org-1", "memory-1") in state["memory_failed"]
    assert events[0].event_type == "embedding.job.failed"


def test_worker_does_not_claim_another_tenant_job():
    state = _state(_job(org_id="org-2"), memory=None)
    events: list[GovernanceEvent] = []
    worker, connection = _worker(state, _Provider([0.2] * 1536), events)

    with connection:
        assert worker.process_once("org-1") is False

    assert state["jobs"][0]["status"] == "pending"
    assert events == []


def test_worker_does_not_claim_job_twice_while_processing():
    state = _state(_job())
    events: list[GovernanceEvent] = []
    worker, connection = _worker(state, _Provider(), events)

    with connection:
        first, _ = worker._claim("org-1")
        second, _ = worker._claim("org-1")

    assert first is not None
    assert second is None


def test_worker_processes_catalog_source_jobs():
    state = _state(
        _job(object_type="catalog_source", object_id="source-1"),
        memory=None,
        catalog=("org-1", "source-1"),
    )
    events: list[GovernanceEvent] = []
    worker, connection = _worker(state, _Provider([0.3] * 1536), events)

    with connection:
        assert worker.process_once("org-1") is True

    assert state["jobs"][0]["status"] == "completed"
    assert state["catalog_ready"][("org-1", "source-1")][0].startswith("[0.3")
