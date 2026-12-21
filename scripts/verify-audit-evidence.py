#!/usr/bin/env python3
"""Verify externally retained WORM audit evidence against the PostgreSQL ledger.

Reads every object under ``<prefix>/<org>/`` in the Object Lock bucket,
recomputes each evidence hash, and requires one matching object per ledger
event. Exits nonzero on any mismatch, missing object, or broken hash chain.

Required environment:
    ORQESTRA_CONTROL_DATABASE_DSN(_FILE)   control-plane PostgreSQL
    ORQESTRA_AUDIT_WORM_BUCKET             Object Lock evidence bucket
    ORQESTRA_AUDIT_WORM_ENDPOINT           S3-compatible endpoint (optional)
    ORQESTRA_AUDIT_WORM_REGION             bucket region (default us-east-1)
    ORQESTRA_AUDIT_WORM_PREFIX             object prefix (default orqestra-audit)

Usage:
    python3 scripts/verify-audit-evidence.py --org org-1 [--org org-2]
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterator
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
for _pkg in sorted((_REPO_ROOT / "packages").iterdir()):
    if _pkg.is_dir():
        sys.path.insert(0, str(_pkg))

from control_api.evidence import expected_evidence, verify_evidence_set  # noqa: E402
from control_api.settings import read_setting, required_setting  # noqa: E402
from execution_kernel import Principal  # noqa: E402
from governed_orchestrator import PostgresControlPlaneStore  # noqa: E402


def _objects(
    client, bucket: str, prefix: str
) -> Iterator[tuple[str, bytes, dict[str, str]]]:
    continuation: str | None = None
    while True:
        kwargs: dict[str, object] = {"Bucket": bucket, "Prefix": prefix}
        if continuation:
            kwargs["ContinuationToken"] = continuation
        response = client.list_objects_v2(**kwargs)
        for item in response.get("Contents", []):
            key = item["Key"]
            stored = client.get_object(Bucket=bucket, Key=key)
            yield key, stored["Body"].read(), stored.get("Metadata", {})
        if not response.get("IsTruncated"):
            return
        continuation = response.get("NextContinuationToken")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--org", action="append", required=True, help="Tenant to verify (repeatable)"
    )
    args = parser.parse_args(argv)

    import boto3

    store = PostgresControlPlaneStore(
        required_setting("ORQESTRA_CONTROL_DATABASE_DSN")
    )
    client = boto3.client(
        "s3",
        endpoint_url=read_setting("ORQESTRA_AUDIT_WORM_ENDPOINT") or None,
        region_name=required_setting(
            "ORQESTRA_AUDIT_WORM_REGION", default="us-east-1"
        ),
    )
    bucket = required_setting("ORQESTRA_AUDIT_WORM_BUCKET")
    prefix = required_setting(
        "ORQESTRA_AUDIT_WORM_PREFIX", default="orqestra-audit"
    ).rstrip("/")

    failures = 0
    for org_id in dict.fromkeys(args.org):
        principal = Principal(user_id="audit-evidence-verifier", org_id=org_id)
        try:
            store.verify_audit_chain(principal)
        except Exception as exc:
            print(f"{org_id}: audit chain verification failed: {exc}")
            failures += 1
            continue
        expected = expected_evidence(store.events_for(principal))
        retained = {"objects": 0}

        def streamed():
            for item in _objects(client, bucket, f"{prefix}/{org_id}/"):
                retained["objects"] += 1
                yield item

        problems = verify_evidence_set(org_id, expected, streamed())
        failures += len(problems)
        for problem in problems:
            print(problem)
        print(
            f"{org_id}: ledger={len(expected)} retained={retained['objects']} "
            f"problems={len(problems)}"
        )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
