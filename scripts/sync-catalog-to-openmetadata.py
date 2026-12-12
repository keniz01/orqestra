#!/usr/bin/env python3
"""Backfill the local catalog into OpenMetadata (Wave 3-C ownership transfer).

Reads every tenant's sources from the PostgreSQL catalog and submits each
table to OpenMetadata through the fail-closed, Presidio-redacted governance
submission client (``control_api.settings.governance_submission_client_from_environment``).
Ensures the OpenMetadata service/database/schema structure exists first
(idempotent PUTs). Every submission appends an audited
``governance.submitted``/``governance.submission_failed`` event via the
PostgreSQL ledger; the script exits nonzero if any source fails to sync.

Required environment:
    ORQESTRA_CONTROL_DATABASE_DSN(_FILE)   control-plane PostgreSQL
    ORQESTRA_OPENMETADATA_ENDPOINT         e.g. http://openmetadata:8585
    ORQESTRA_OPENMETADATA_API_TOKEN(_FILE) bearer token (when OM auth is on)
    ORQESTRA_PRESIDIO_ANALYZER_ENDPOINT / ORQESTRA_PRESIDIO_ANONYMIZER_ENDPOINT
        (defaults: http://presidio-analyzer:3000/analyze, .../anonymize)

Usage:
    python3 scripts/sync-catalog-to-openmetadata.py [--org org-1 ...]
        [--database orqestra] [--service orqestra-postgres]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

_REPO_ROOT = Path(__file__).resolve().parent.parent
for _pkg in sorted((_REPO_ROOT / "packages").iterdir()):
    if _pkg.is_dir():
        sys.path.insert(0, str(_pkg))

import psycopg  # noqa: E402

from control_api.settings import (  # noqa: E402
    governance_submission_client_from_environment,
    read_setting,
    required_setting,
)
from execution_kernel import Principal  # noqa: E402
from governed_orchestrator import (  # noqa: E402
    PostgresControlPlaneStore,
    PostgresGovernanceLedger,
)
from semantic_catalog import PostgresSemanticCatalog  # noqa: E402
from semantic_catalog.openmetadata_sync import CatalogOpenMetadataSync  # noqa: E402


def _om_request(method: str, path: str, payload: dict | None = None) -> tuple[int, object]:
    endpoint = required_setting("ORQESTRA_OPENMETADATA_ENDPOINT").rstrip("/")
    token = read_setting("ORQESTRA_OPENMETADATA_API_TOKEN")
    headers = {"content-type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(endpoint + path, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {}
        return exc.code, parsed
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError("OpenMetadata endpoint is unreachable.") from exc


def _ensure_structure(service: str, database: str, schemas: set[str]) -> None:
    # OM 2.1 rejects a plain `password` field in the stored connection
    # config (secret encryption expects a managed secret ref); the
    # connection is only structural metadata here, so omit credentials.
    status, _ = _om_request(
        "PUT",
        "/api/v1/services/databaseServices",
        {
            "name": service,
            "serviceType": "Postgres",
            "connection": {
                "config": {
                    "type": "Postgres",
                    "username": read_setting("ORQESTRA_OPENMETADATA_SERVICE_USERNAME") or "orqestra",
                    "hostPort": read_setting("ORQESTRA_OPENMETADATA_SERVICE_HOSTPORT") or "postgres:5432",
                    "database": read_setting("ORQESTRA_OPENMETADATA_SERVICE_DATABASE") or "orqestra",
                }
            },
        },
    )
    if status >= 300:
        raise RuntimeError(f"OpenMetadata service ensure failed with HTTP {status}.")
    status, _ = _om_request(
        "PUT", "/api/v1/databases", {"name": database, "service": service}
    )
    if status >= 300:
        raise RuntimeError(f"OpenMetadata database ensure failed with HTTP {status}.")
    for schema in sorted(schemas):
        status, _ = _om_request(
            "PUT",
            "/api/v1/databaseSchemas",
            {"name": schema, "database": f"{service}.{database}"},
        )
        if status >= 300:
            raise RuntimeError(
                f"OpenMetadata schema ensure failed for {schema} with HTTP {status}."
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", action="append", default=[], help="Restrict to this org (repeatable)")
    parser.add_argument("--database", default="orqestra")
    parser.add_argument("--service", default="orqestra-postgres")
    args = parser.parse_args(argv)

    dsn = required_setting("ORQESTRA_CONTROL_DATABASE_DSN")
    store = PostgresControlPlaneStore(dsn)
    ledger = PostgresGovernanceLedger(store)
    client = governance_submission_client_from_environment(audit_sink=ledger)
    if client is None:
        print("ORQESTRA_OPENMETADATA_ENDPOINT is required for catalog sync.", file=sys.stderr)
        return 2

    catalog = PostgresSemanticCatalog(dsn)
    with psycopg.connect(dsn) as connection:
        rows = connection.execute(
            "SELECT DISTINCT org_id FROM catalog_sources ORDER BY org_id"
        ).fetchall()
    orgs = [str(r[0]) for r in rows if not args.org or str(r[0]) in args.org]

    sources_by_org: dict[str, list] = {}
    schemas: set[str] = set()
    for org in orgs:
        principal = Principal(user_id="catalog-sync", org_id=org)
        sources = list(catalog.read(principal))
        sources_by_org[org] = sources
        schemas.update(s.source_id for s in sources)

    _ensure_structure(args.service, args.database, schemas)
    sync = CatalogOpenMetadataSync(
        client, database=args.database, service=args.service
    )

    failures = 0
    total_tables = 0
    for org, sources in sources_by_org.items():
        principal = Principal(user_id="catalog-sync", org_id=org)
        for source in sources:
            try:
                count = sync.sync_source(principal, source)
            except Exception as exc:
                failures += 1
                print(f"FAILED {org}/{source.source_id}: {type(exc).__name__}: {exc}")
                continue
            total_tables += count
            print(f"SYNCED {org}/{source.source_id} tables={count}")
    print(f"orgs={len(orgs)} tables_synced={total_tables} failures={failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
