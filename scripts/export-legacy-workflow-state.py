#!/usr/bin/env python3
"""Export legacy workflow-reliability state for Temporal cutover evidence.

Reads the four legacy tables from the control-plane PostgreSQL database and
writes the deterministic ``{tables, manifest}`` artifact produced by
``temporal_workflows.export.export_legacy_workflow_state`` (per-table row counts
and SHA-256 checksums plus an overall manifest checksum). Rows without
explicit tenant ownership are rejected by the export function — ownership is
never inferred.

Usage:
    ORQESTRA_CONTROL_DATABASE_DSN=postgresql://... \
        python3 scripts/export-legacy-workflow-state.py --output export.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

_REPO_ROOT = Path(__file__).resolve().parent.parent
for _pkg in sorted((_REPO_ROOT / "packages").iterdir()):
    if _pkg.is_dir():
        sys.path.insert(0, str(_pkg))

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from temporal_workflows.export import _TABLE_KEYS, export_legacy_workflow_state  # noqa: E402


def _jsonable(value: object) -> object:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    return value


def fetch_tables(connection) -> dict[str, list[dict[str, object]]]:
    tables: dict[str, list[dict[str, object]]] = {}
    with connection.cursor(row_factory=dict_row) as cursor:
        for table in _TABLE_KEYS:
            cursor.execute(f"SELECT * FROM {table}")
            tables[table] = [
                {str(k): _jsonable(v) for k, v in row.items()}
                for row in cursor.fetchall()
            ]
    return tables


def _dsn_from_environment() -> str:
    from control_api.settings import required_setting

    return required_setting("ORQESTRA_CONTROL_DATABASE_DSN")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, help="Artifact JSON path")
    args = parser.parse_args(argv)

    with psycopg.connect(_dsn_from_environment()) as connection:
        tables = fetch_tables(connection)
    artifact = export_legacy_workflow_state(tables)
    output = Path(args.output)
    output.write_text(
        json.dumps(artifact, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    manifest = artifact["manifest"]
    print(
        f"exported {sum(t['row_count'] for t in manifest['tables'].values())} rows "
        f"manifest_sha256={manifest['sha256']} -> {output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
