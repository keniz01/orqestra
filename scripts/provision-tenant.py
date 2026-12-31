#!/usr/bin/env python3
"""Provision or disable a tenant binding in the durable control plane."""

from __future__ import annotations

import argparse
import json
import re
from urllib.parse import urlsplit

_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")
_SECRET = re.compile(r"^[A-Za-z0-9_./:-]{1,512}$")


def _required(value: str, label: str, pattern: re.Pattern[str] = _IDENTIFIER) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value.strip()):
        raise ValueError(f"invalid {label}")
    return value.strip()


def _validate_target(value: str) -> str:
    target = value.strip()
    parsed = urlsplit(target)
    if not parsed.scheme or parsed.username is not None or parsed.password is not None:
        raise ValueError("target must be a credential-free URL")
    return target


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--org", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--target")
    parser.add_argument("--secret-ref")
    parser.add_argument("--expected-version", type=int)
    parser.add_argument("--status", choices=("provisioning", "active", "disabled", "retiring"), default="provisioning")
    parser.add_argument("--disable", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    org_id = _required(args.org, "organization")
    database_id = _required(args.database, "database")
    if args.disable:
        operation = {"operation": "disable", "org_id": org_id, "database_id": database_id}
    else:
        if args.target is None or args.secret_ref is None:
            raise SystemExit("--target and --secret-ref are required unless --disable is used")
        operation = {
            "operation": "provision",
            "org_id": org_id,
            "database_id": database_id,
            "target": _validate_target(args.target),
            "secret_ref": _required(args.secret_ref, "secret reference", _SECRET),
            "status": args.status,
        }
    output_operation = {
        key: value for key, value in operation.items() if key != "secret_ref"
    }
    if "secret_ref" in operation:
        output_operation["secret_ref_present"] = True
    print(json.dumps(output_operation, sort_keys=True))
    if args.dry_run:
        return
    from control_api.tenant_registry import PostgresTenantBindingRepository

    repository = PostgresTenantBindingRepository(args.dsn)
    if args.disable:
        binding = repository.set_status(
            org_id=org_id, database_id=database_id,
            status="disabled", expected_version=args.expected_version,
        )
    else:
        binding = repository.upsert_binding(
            org_id=org_id, database_id=database_id,
            connector_type="postgres", target=operation["target"],
            secret_ref=operation["secret_ref"], expected_version=args.expected_version,
        )
        if args.status != "provisioning":
            binding = repository.set_status(
                org_id=org_id, database_id=database_id,
                status=args.status, expected_version=binding.configuration_version,
            )
    print(json.dumps({
        "org_id": binding.org_id,
        "database_id": binding.database_id,
        "status": binding.status,
        "configuration_version": binding.configuration_version,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
