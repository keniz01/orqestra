"""Runtime guards for production security invariants."""

from __future__ import annotations

import os


def is_production() -> bool:
    """Return whether the process is running in a production environment."""

    return os.getenv("ORQESTRA_ENVIRONMENT", "").strip().lower() in {
        "production",
        "prod",
    }


def require_durable_catalog(database: str) -> None:
    """Reject an ephemeral catalog when production mode is explicitly enabled."""

    if is_production() and database.strip() == ":memory:":
        raise RuntimeError(
            "Production requires a durable catalog; ORQESTRA_CATALOG_DB "
            "must not be ':memory:'."
        )


def require_durable_memory_store() -> None:
    """Reject the process-local memory store in production."""

    if is_production():
        raise RuntimeError(
            "Production requires a durable, tenant-enforced memory store; "
            "the in-memory store is not supported."
        )
