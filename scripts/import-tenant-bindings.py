#!/usr/bin/env python3
"""Validate and import the bootstrap tenant mapping into the control plane."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import psycopg

_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")
_SECRET = re.compile(r"^[A-Za-z0-9_./:-]{1,512}$")


def load_bindings(path: Path) -> list[tuple[str, str, str, str]]:
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if not isinstance(data, dict) or not data:
        raise ValueError("tenant binding file must be a non-empty object")
    result = []
    for org_id, databases in data.items():
        _identifier(org_id, "organization")
        if not isinstance(databases, dict) or not databases:
            raise ValueError(f"{org_id}: databases must be a non-empty object")
        for database_id, value in databases.items():
            _identifier(database_id, "database")
            if isinstance(value, str):
                target, secret_ref = value, f"connectors/{org_id}/{database_id}"
            elif isinstance(value, dict):
                target, secret_ref = value.get("target"), value.get("secret_ref")
            else:
                raise ValueError(f"{org_id}/{database_id}: invalid binding")
            if not isinstance(target, str) or not target.strip():
                raise ValueError(f"{org_id}/{database_id}: target is required")
            parsed = urlsplit(target.strip())
            if parsed.username is not None or parsed.password is not None:
                raise ValueError(f"{org_id}/{database_id}: target contains credentials")
            if not isinstance(secret_ref, str) or not _SECRET.fullmatch(secret_ref.strip()):
                raise ValueError(f"{org_id}/{database_id}: invalid secret_ref")
            result.append((org_id.strip(), database_id.strip(), target.strip(), secret_ref.strip()))
    return result


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result


def _identifier(value: object, label: str) -> None:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value.strip()):
        raise ValueError(f"invalid {label} identifier")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--dsn", default=None)
    parser.add_argument("--mode", choices=("local", "production"), default="local")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    bindings = load_bindings(args.file)
    print(json.dumps({"count": len(bindings), "databases": [f"{o}/{d}" for o, d, _, _ in bindings]}))
    if args.dry_run:
        return
    if not args.dsn:
        raise SystemExit("--dsn is required unless --dry-run is used")
    with psycopg.connect(args.dsn) as connection:
        with connection.transaction():
            for org_id, database_id, target, secret_ref in bindings:
                connection.execute(
                    "SELECT set_config('app.org_id', %s, true)", (org_id,)
                )
                row = connection.execute(
                    """INSERT INTO tenant_database_bindings
                       (org_id, database_id, connector_type, target, secret_ref, status)
                       VALUES (%s, %s, 'postgres', %s, %s, 'active')
                       ON CONFLICT (org_id, database_id) DO UPDATE SET
                         target = EXCLUDED.target, secret_ref = EXCLUDED.secret_ref,
                         status = 'active',
                         configuration_version = tenant_database_bindings.configuration_version + 1
                       RETURNING configuration_version""",
                    (org_id, database_id, target, secret_ref),
                ).fetchone()
                connection.execute(
                    """INSERT INTO tenant_binding_events
                       (org_id, database_id, configuration_version, event_type)
                       VALUES (%s, %s, %s, 'binding.imported')
                       ON CONFLICT (org_id, database_id, configuration_version) DO NOTHING""",
                    (org_id, database_id, row[0]),
                )


if __name__ == "__main__":
    main()
