# Archive and Legal Hold

**Status:** Local staging implementation
**As of:** 2026-12-22
**Code:** `packages/governance/governance/archive.py`
**Tests:** `packages/governance/tests/test_archive.py`,
`tests/integration/test_archive_live.py` (`scripts/verify-archive.sh`)

## What is enforced

`S3ObjectLockArchive` administers legal holds on an S3 Object Lock bucket.
The archive backend, not application logic alone, prevents protected records
from being removed:

- **Object Lock retention:** evidence objects are written with
  `COMPLIANCE` retention, which cannot be shortened or deleted before expiry.
- **Legal hold:** an independent `ON`/`OFF` flag that blocks deletion even
  after retention expires.
- **Tenant scoping:** every key must live under `<prefix>/<org_id>/`; keys
  containing `..` segments or belonging to another tenant are rejected.
- **Role gate:** only the `admin` or `archive_admin` roles may apply or
  release a hold.
- **Audit:** every legal-hold change appends a tenant-scoped
  `archive.legal_hold` governance event recording actor, decision, reason,
  and key.

## Operations

- Apply: `S3ObjectLockArchive.apply_legal_hold(principal, key, reason=...,
  auditor=...)`
- Release: `S3ObjectLockArchive.release_legal_hold(...)` (same authority and
  audit path as apply)
- Inspect: `S3ObjectLockArchive.legal_hold_status(principal, key)`

The live tests run against the local RustFS WORM store:

```bash
RUSTFS_ACCESS_KEY=... RUSTFS_SECRET_KEY=... ./scripts/verify-archive.sh
```

The script starts a temporary TCP forwarder because RustFS listens only on the
internal Compose network. Live coverage: a held object version cannot be
deleted until the hold is released, and a `COMPLIANCE`-retained version cannot
be deleted or have its retention shortened before expiry.

## Ownership

- The application enforces tenant scoping, role separation, and audit.
- The archive bucket, its retention defaults, and production credentials are
  operator-owned.
- Releasing a hold is an administrative action; it does not delete the
  evidence, which remains under retention until expiry.

## Compliance limitation

Object Lock enforcement in local staging demonstrates storage-level
immutability and application behavior. It does **not** establish a certified
compliant archive. Any claim of certified compliance requires independent
evidence that the storage configuration, procedures, and operating
organization meet the applicable standard.
