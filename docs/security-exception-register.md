# Security Exception Register

**Status:** Living register
**As of:** 2026-12-18

This register records temporary exceptions to the security hardening baseline.
Each exception has an owner, an expiry, and a removal issue; an exception is
not permission to extend the legacy design indefinitely.

| Exception | Owner | Reason | Expiry | Removal issue |
|---|---|---|---|---|
| Self-hosted OIDC provider deployment | Platform security | The application now requires an operator-managed OIDC issuer; this repository does not provision Keycloak or Authentik. | 2027-03-31 | #71 |

Exceptions expire automatically unless the owner renews them with updated
evidence and a new removal date; renewal does not make the exception a
production security guarantee.
