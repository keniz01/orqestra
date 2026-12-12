"""Memory service errors (PostgreSQL implementation in postgres_store)."""

from __future__ import annotations





class MemoryAuthorizationError(PermissionError):
    """Raised when a principal crosses a memory authorization boundary."""


class MemoryNotFound(LookupError):
    """Raised when a memory record does not exist."""


