#!/usr/bin/env python3
"""Append a redacted credential-rotation event to the governance ledger.

Run this after rotating a connector, model, or session credential. Only the
credential reference and rotation time are recorded; never the secret value.

Required environment:
    ORQESTRA_CONTROL_DATABASE_DSN(_FILE)   control-plane PostgreSQL

Usage:
    python3 scripts/record-rotation-evidence.py --org org-1 --actor ops-1 \
        --credential connectors/org-1/default [--rotated-at 2026-12-21T12:00:00Z]
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
for _pkg in sorted((_REPO_ROOT / "packages").iterdir()):
    if _pkg.is_dir():
        sys.path.insert(0, str(_pkg))

from control_api.audit import record_credential_rotation  # noqa: E402
from control_api.settings import required_setting  # noqa: E402
from execution_kernel import Principal  # noqa: E402
from governed_orchestrator import PostgresControlPlaneStore  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", required=True)
    parser.add_argument("--actor", required=True)
    parser.add_argument("--credential", required=True)
    parser.add_argument("--rotated-at", default=None)
    args = parser.parse_args(argv)

    rotated_at = None
    if args.rotated_at:
        rotated_at = datetime.fromisoformat(args.rotated_at.replace("Z", "+00:00"))
    store = PostgresControlPlaneStore(
        required_setting("ORQESTRA_CONTROL_DATABASE_DSN")
    )
    event = record_credential_rotation(
        store,
        Principal(user_id=args.actor, org_id=args.org),
        credential_reference=args.credential,
        rotated_at=rotated_at,
    )
    print(f"recorded {event.event_type} for {args.org} at {event.occurred_at}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
