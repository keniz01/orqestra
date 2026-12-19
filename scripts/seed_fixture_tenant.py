#!/usr/bin/env python3
"""Seed a demo tenant's semantic catalog and memory.

Gives context assembly something real to work with on a fresh environment:
two catalogued sources with tables, columns, classifications, and a handful
of tenant-scoped memories at different sensitivity levels. The seed is
idempotent: catalog sources upsert by source id and memories use deterministic
ids.

Required environment:
    ORQESTRA_CONTROL_DATABASE_DSN(_FILE)   control-plane PostgreSQL

Usage:
    ORQESTRA_CONTROL_DATABASE_DSN=postgresql://... \
        python3 scripts/seed_fixture_tenant.py [--org demo-tenant] \
        [--user demo-analyst]
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

_REPO_ROOT = Path(__file__).resolve().parent.parent
_packages_dir = _REPO_ROOT / "packages"
if _packages_dir.is_dir():
    for _pkg in sorted(_packages_dir.iterdir()):
        if _pkg.is_dir():
            sys.path.insert(0, str(_pkg))

from execution_kernel import Principal  # noqa: E402
from memory_service import (  # noqa: E402
    MemoryClassification,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    PostgresMemoryStore,
    RetentionClass,
)
from semantic_catalog import (  # noqa: E402
    Classification,
    ColumnMetadata,
    DataSourceMetadata,
    PostgresSemanticCatalog,
    Provenance,
    SourceKind,
    TableMetadata,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _table(
    org_id: str,
    source_id: str,
    name: str,
    description: str,
    columns: tuple[tuple[str, str, Classification], ...],
    now: datetime,
) -> TableMetadata:
    table_id = f"{source_id}.{name}"
    return TableMetadata(
        tenant_id=org_id,
        source_id=source_id,
        table_id=table_id,
        name=name,
        description=description,
        provenance=Provenance("demo-seed", table_id, now, "seed-fixture-tenant"),
        columns=tuple(
            ColumnMetadata(
                tenant_id=org_id,
                source_id=source_id,
                table_id=table_id,
                name=column_name,
                data_type=data_type,
                classification=classification,
                description=column_description,
                provenance=Provenance(
                    "demo-seed", f"{table_id}.{column_name}", now, "seed-fixture-tenant"
                ),
            )
            for column_name, data_type, classification, column_description in columns
        ),
    )


def fixture_sources(
    org_id: str, *, now: datetime | None = None
) -> tuple[DataSourceMetadata, ...]:
    """Return the deterministic demo catalog for one tenant."""

    observed = now or _now()
    warehouse_id = "demo-warehouse"
    marketing_id = "demo-marketing"
    return (
        DataSourceMetadata(
            tenant_id=org_id,
            source_id=warehouse_id,
            name="Demo analytics warehouse",
            kind=SourceKind.WAREHOUSE,
            description="Orders, customers, and monthly revenue for the demo tenant.",
            provenance=Provenance(
                "demo-seed", warehouse_id, observed, "seed-fixture-tenant"
            ),
            tables=(
                _table(
                    org_id,
                    warehouse_id,
                    "orders",
                    "One row per customer order.",
                    (
                        ("order_id", "text", Classification.PUBLIC, "Stable order identifier."),
                        ("amount", "numeric", Classification.INTERNAL, "Order total in USD."),
                        ("region", "text", Classification.INTERNAL, "Sales region."),
                        ("ordered_at", "timestamptz", Classification.INTERNAL, "Order timestamp."),
                    ),
                    observed,
                ),
                _table(
                    org_id,
                    warehouse_id,
                    "customers",
                    "Customer profiles and segments.",
                    (
                        ("customer_id", "text", Classification.PUBLIC, "Stable customer identifier."),
                        ("segment", "text", Classification.INTERNAL, "Commercial segment."),
                        ("region", "text", Classification.INTERNAL, "Customer region."),
                        ("email", "text", Classification.CONFIDENTIAL, "Contact email address."),
                    ),
                    observed,
                ),
                _table(
                    org_id,
                    warehouse_id,
                    "revenue",
                    "Monthly revenue by region.",
                    (
                        ("month", "date", Classification.INTERNAL, "Reporting month."),
                        ("amount", "numeric", Classification.INTERNAL, "Recognized revenue in USD."),
                        ("region", "text", Classification.INTERNAL, "Sales region."),
                    ),
                    observed,
                ),
            ),
        ),
        DataSourceMetadata(
            tenant_id=org_id,
            source_id=marketing_id,
            name="Demo marketing API",
            kind=SourceKind.API,
            description="Campaign spend for the demo tenant.",
            provenance=Provenance(
                "demo-seed", marketing_id, observed, "seed-fixture-tenant"
            ),
            tables=(
                _table(
                    org_id,
                    marketing_id,
                    "campaigns",
                    "Marketing campaigns and spend.",
                    (
                        ("campaign_id", "text", Classification.PUBLIC, "Stable campaign identifier."),
                        ("channel", "text", Classification.INTERNAL, "Acquisition channel."),
                        ("spend", "numeric", Classification.INTERNAL, "Spend in USD."),
                    ),
                    observed,
                ),
            ),
        ),
    )


def fixture_memories(
    org_id: str, user_id: str, *, now: datetime | None = None
) -> tuple[MemoryRecord, ...]:
    """Return the deterministic demo memories for one tenant."""

    recorded = now or _now()

    def record(index: int, content: str, classification: MemoryClassification) -> MemoryRecord:
        return MemoryRecord(
            org_id=org_id,
            scope=MemoryScope.TENANT,
            scope_id=org_id,
            content=content,
            classification=classification,
            retention=MemoryRetention(RetentionClass.STANDARD),
            provenance=MemoryProvenance(
                "demo-seed",
                f"fixture-memory-{index}",
                user_id,
                "Seeded demo tenant memory.",
            ),
            memory_id=str(uuid5(NAMESPACE_URL, f"orqestra:fixture:{org_id}:{index}")),
            created_at=recorded,
        )

    return (
        record(
            1,
            "Revenue is reported monthly in demo-warehouse.revenue.",
            MemoryClassification.PUBLIC,
        ),
        record(
            2,
            "Order totals are stored in USD in demo-warehouse.orders.amount.",
            MemoryClassification.INTERNAL,
        ),
        record(
            3,
            "Customer contact emails must never leave the tenant boundary.",
            MemoryClassification.CONFIDENTIAL,
        ),
        record(
            4,
            "Restricted incident notes are available only to the security team.",
            MemoryClassification.RESTRICTED,
        ),
    )


def seed_fixture_tenant(
    catalog: PostgresSemanticCatalog,
    memory: PostgresMemoryStore,
    principal: Principal,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Upsert the demo catalog and memories for the principal's tenant."""

    sources = fixture_sources(principal.org_id, now=now)
    for source in sources:
        catalog.upsert(principal, source)
    memories = fixture_memories(principal.org_id, principal.user_id, now=now)
    for item in memories:
        memory.write(principal, item)
    return {"sources": len(sources), "memories": len(memories)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--org", default="demo-tenant", help="tenant organization id")
    parser.add_argument("--user", default="demo-analyst", help="seeding user id")
    parser.add_argument(
        "--dsn",
        default=None,
        help="control database DSN (defaults to ORQESTRA_CONTROL_DATABASE_DSN)",
    )
    args = parser.parse_args()

    from control_api.settings import required_setting

    dsn = args.dsn or required_setting("ORQESTRA_CONTROL_DATABASE_DSN")
    principal = Principal(
        user_id=args.user,
        org_id=args.org,
        roles=frozenset({"admin"}),
    )
    counts = seed_fixture_tenant(
        PostgresSemanticCatalog(dsn),
        PostgresMemoryStore(dsn),
        principal,
    )
    print(
        f"Seeded tenant {args.org}: {counts['sources']} catalog sources, "
        f"{counts['memories']} memories."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
