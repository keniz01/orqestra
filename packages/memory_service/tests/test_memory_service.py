import os
from datetime import datetime, timedelta, timezone

import psycopg

import pytest

from execution_kernel import Principal
from memory_service import (
    PostgresMemoryStore,
    MemoryAuthorizationError,
    MemoryClassification,
    MemoryNotFound,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    PresidioRedactionProvider,
    RetentionClass,
    RedactionProviderError,
    RedactionUnavailableError,
    TenantScopedRedactionBoundary,
)


def _store(max_results: int = 100) -> PostgresMemoryStore:
    dsn = os.environ.get("ORQESTRA_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Docker PostgreSQL is not running for the live integration test.")
    with psycopg.connect(dsn) as connection:
        connection.execute("TRUNCATE memory_records RESTART IDENTITY CASCADE")
    return PostgresMemoryStore(dsn, max_results=max_results)


def principal(user_id: str, org_id: str = "org-1") -> Principal:
    return Principal(user_id=user_id, org_id=org_id)


def record(
    *,
    org_id: str = "org-1",
    scope: MemoryScope = MemoryScope.TENANT,
    owner_user_id: str | None = None,
    classification: MemoryClassification = MemoryClassification.INTERNAL,
    retention: MemoryRetention | None = None,
) -> MemoryRecord:
    return MemoryRecord(
        org_id=org_id,
        scope=scope,
        scope_id=owner_user_id if scope is MemoryScope.USER else org_id,
        owner_user_id=owner_user_id,
        content="A bounded memory.",
        classification=classification,
        retention=retention
        or MemoryRetention(RetentionClass.STANDARD),
        provenance=MemoryProvenance(
            source="task_observation",
            source_id="task-1",
            recorded_by="user-1",
            reason="Capture a verified observation.",
        ),
    )


def test_memory_writes_and_reads_are_tenant_and_scope_isolated():
    store = _store()
    tenant_memory = store.write(principal("writer"), record())
    private_memory = store.write(
        principal("writer"),
        record(scope=MemoryScope.USER, owner_user_id="writer"),
    )

    assert store.get(principal("reader"), tenant_memory.memory_id, scope_id="org-1") == tenant_memory
    assert store.retrieve(principal("reader"), scope_id="org-1") == (tenant_memory,)
    with pytest.raises(MemoryNotFound):
        store.get(principal("other", "org-2"), tenant_memory.memory_id, scope_id="org-1")
    with pytest.raises(MemoryAuthorizationError):
        store.get(principal("reader"), private_memory.memory_id, scope_id="writer")


def test_classification_and_retention_metadata_are_validated():
    with pytest.raises(ValueError, match="classification"):
        MemoryRecord(
            org_id="org-1",
            scope=MemoryScope.TENANT,
            scope_id="org-1",
            content="content",
            classification="secret",  # type: ignore[arg-type]
            retention=MemoryRetention(RetentionClass.STANDARD),
            provenance=record().provenance,
        )
    with pytest.raises(ValueError, match="requires expires_at"):
        MemoryRetention(RetentionClass.EPHEMERAL)
    with pytest.raises(ValueError, match="timezone"):
        MemoryRetention(RetentionClass.TASK, datetime.now())
    with pytest.raises(ValueError, match="scope_id"):
        MemoryRecord(
            org_id="org-1",
            scope=MemoryScope.TENANT,
            scope_id="another-scope",
            content="content",
            classification=MemoryClassification.INTERNAL,
            retention=MemoryRetention(RetentionClass.STANDARD),
            provenance=record().provenance,
        )
    with pytest.raises(ValueError, match="scope_id"):
        MemoryRecord(
            org_id="org-1",
            scope=MemoryScope.USER,
            scope_id="another-user",
            owner_user_id="user-1",
            content="content",
            classification=MemoryClassification.INTERNAL,
            retention=MemoryRetention(RetentionClass.STANDARD),
            provenance=record().provenance,
        )


def test_provenance_is_required():
    with pytest.raises(TypeError):
        MemoryRecord(  # type: ignore[call-arg]
            org_id="org-1",
            scope=MemoryScope.TENANT,
            scope_id="scope-1",
            content="content",
            classification=MemoryClassification.INTERNAL,
            retention=MemoryRetention(RetentionClass.STANDARD),
        )
    with pytest.raises(ValueError, match="source"):
        MemoryProvenance("", "source-1", "user-1", "reason")


def test_tenant_scoped_redaction_passes_only_authorized_tenant_and_returns_redacted_text():
    class Provider:
        def __init__(self):
            self.call = None

        def redact(self, *, org_id, text):
            self.call = (org_id, text)
            return text.replace("person@example.com", "[REDACTED]")

    provider = Provider()
    boundary = TenantScopedRedactionBoundary(provider)
    result = boundary.redact(
        principal("writer"), org_id="org-1", text="Contact person@example.com"
    )
    assert result == "Contact [REDACTED]"
    assert provider.call == ("org-1", "Contact person@example.com")


def test_tenant_scoped_redaction_fails_closed_for_cross_tenant_and_provider_failure():
    class Provider:
        def __init__(self, error):
            self.error = error
            self.called = False

        def redact(self, *, org_id, text):
            self.called = True
            raise self.error

    provider = Provider(RedactionProviderError("sensitive provider details"))
    boundary = TenantScopedRedactionBoundary(provider)
    with pytest.raises(PermissionError):
        boundary.redact(principal("writer"), org_id="org-2", text="private")
    assert not provider.called

    with pytest.raises(RedactionUnavailableError) as error:
        boundary.redact(principal("writer"), org_id="org-1", text="private")
    assert "sensitive provider details" not in str(error.value)
    assert "private" not in str(error.value)


def test_tenant_scoped_redaction_rejects_empty_provider_result():
    class Provider:
        def redact(self, *, org_id, text):
            return " "

    boundary = TenantScopedRedactionBoundary(Provider())
    with pytest.raises(RedactionUnavailableError):
        boundary.redact(principal("writer"), org_id="org-1", text="private")


def test_presidio_provider_sends_analysis_then_anonymization(monkeypatch):
    requests = []

    class Response:
        def __init__(self, value):
            self.value = value

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(self.value).encode("utf-8")

    responses = iter(
        [
            [{"entity_type": "EMAIL_ADDRESS", "start": 8, "end": 25, "score": 1.0}],
            {"text": "Contact [REDACTED]"},
        ]
    )

    def fake_urlopen(request, *, timeout):
        requests.append((request.full_url, json.loads(request.data), timeout))
        return Response(next(responses))

    import json

    monkeypatch.setattr("memory_service.redaction.urlopen", fake_urlopen)
    provider = PresidioRedactionProvider(
        "http://presidio-analyzer:3000/analyze",
        "http://presidio-anonymizer:3000/anonymize",
    )
    assert provider.redact(org_id="org-1", text="Contact alice@example.com") == (
        "Contact [REDACTED]"
    )
    assert [item[0] for item in requests] == [
        "http://presidio-analyzer:3000/analyze",
        "http://presidio-anonymizer:3000/anonymize",
    ]
    assert requests[0][1]["language"] == "en"
    assert requests[1][1]["analyzer_results"][0]["entity_type"] == "EMAIL_ADDRESS"
    assert requests[1][1]["anonymizers"]["DEFAULT"] == {
        "type": "replace",
        "new_value": "[REDACTED]",
    }


def test_presidio_provider_hides_transport_and_malformed_failures(monkeypatch):
    from urllib.error import URLError

    def unavailable(*args, **kwargs):
        raise URLError("private endpoint details")

    monkeypatch.setattr("memory_service.redaction.urlopen", unavailable)
    provider = PresidioRedactionProvider("http://analyzer/analyze", "http://anonymizer")
    with pytest.raises(RedactionProviderError) as error:
        provider.redact(org_id="org-1", text="private")
    assert "private endpoint details" not in str(error.value)


def test_retrieval_is_bounded_and_excludes_expired_records():
    store = _store(max_results=2)
    for _ in range(3):
        store.write(principal("writer"), record())
    expired = record(
        retention=MemoryRetention(
            RetentionClass.TASK,
            datetime.now(timezone.utc) - timedelta(seconds=1),
        )
    )
    store.write(principal("writer"), expired)

    assert len(store.retrieve(principal("reader"), scope_id="org-1", limit=2)) == 2
    assert expired.memory_id not in {
        item.memory_id for item in store.retrieve(principal("reader"), scope_id="org-1", limit=2)
    }
    with pytest.raises(ValueError, match="between"):
        store.retrieve(principal("reader"), scope_id="org-1", limit=3)


def test_postgres_memory_store_preserves_tenant_scope_after_reopen():
    first_store = _store()
    tenant_memory = first_store.write(principal("writer"), record())

    second_store = PostgresMemoryStore(
        os.environ["ORQESTRA_TEST_POSTGRES_DSN"]
    )
    assert second_store.get(principal("reader"), tenant_memory.memory_id, scope_id="org-1") == tenant_memory
    with pytest.raises(MemoryNotFound):
        second_store.get(principal("other", "org-2"), tenant_memory.memory_id, scope_id="org-1")
