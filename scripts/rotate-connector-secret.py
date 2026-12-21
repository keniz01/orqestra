#!/usr/bin/env python3
"""Rotate one connector secret and append audited rotation evidence.

Writes the new value to the configured secret manager, verifies the read-back,
and appends a redacted ``credential.rotated`` governance event. The secret
value is never printed.

Required environment:
    ORQESTRA_CONTROL_DATABASE_DSN(_FILE)   control-plane PostgreSQL
    AWS_ENDPOINT_URL                      secret manager endpoint (optional)
    AWS credentials                       standard provider chain

Usage:
    python3 scripts/rotate-connector-secret.py --org org-1 \
        --credential connectors/org-1/default --value-file /run/secrets/new.json \
        [--actor ops-1] [--endpoint http://localhost:4566] [--region us-east-1]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
for _pkg in sorted((_REPO_ROOT / "packages").iterdir()):
    if _pkg.is_dir():
        sys.path.insert(0, str(_pkg))

from control_api.secrets_rotation import rotate_secret  # noqa: E402
from control_api.settings import read_setting, required_setting  # noqa: E402
from execution_kernel import Principal  # noqa: E402
from governed_orchestrator import PostgresControlPlaneStore  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", required=True)
    parser.add_argument("--credential", required=True)
    parser.add_argument("--value-file", required=True)
    parser.add_argument("--actor", default="ops-rotation")
    parser.add_argument("--endpoint", default=None)
    parser.add_argument("--region", default=None)
    args = parser.parse_args(argv)

    import boto3

    value = Path(args.value_file).read_text(encoding="utf-8").strip()
    client = boto3.client(
        "secretsmanager",
        endpoint_url=args.endpoint or read_setting("AWS_ENDPOINT_URL") or None,
        region_name=args.region
        or read_setting("AWS_DEFAULT_REGION")
        or "us-east-1",
    )
    store = PostgresControlPlaneStore(
        required_setting("ORQESTRA_CONTROL_DATABASE_DSN")
    )
    result = rotate_secret(
        client,
        store,
        Principal(user_id=args.actor, org_id=args.org),
        credential_reference=args.credential,
        new_value=value,
    )
    print(
        f"rotated {result.credential_reference} "
        f"version={result.version_id} event={result.event_id}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
