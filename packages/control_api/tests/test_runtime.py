import pytest

from control_api.runtime import (
    require_durable_catalog,
    require_durable_memory_store,
)


def test_production_rejects_ephemeral_catalog(monkeypatch):
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", "production")

    with pytest.raises(RuntimeError, match="durable catalog"):
        require_durable_catalog(":memory:")


def test_production_rejects_in_memory_memory_store(monkeypatch):
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", "production")

    with pytest.raises(RuntimeError, match="durable"):
        require_durable_memory_store()


def test_non_production_allows_reference_stores(monkeypatch):
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", "development")

    require_durable_catalog(":memory:")
    require_durable_memory_store()
