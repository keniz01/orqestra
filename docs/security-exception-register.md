# Security Exception Register

This register records temporary exceptions to the security hardening baseline.
Each exception has an owner, an expiry, and a removal issue; an exception is
not permission to extend the legacy design indefinitely.

| Exception | Owner | Reason | Expiry | Removal issue |
|---|---|---|---|---|
| SQLite and in-memory stores under `packages/**/sqlite_store.py` and test fixtures | Platform engineering | They support local development and contract tests; production wiring uses PostgreSQL. | 2027-06-30 | #73 |
| Self-hosted OIDC provider deployment | Platform security | The application now requires an operator-managed OIDC issuer; this repository does not provision Keycloak or Authentik. | 2027-03-31 | #71 |

Exceptions expire automatically unless the owner renews them with updated
evidence and a new removal date; renewal does not make the exception a
production security guarantee.
