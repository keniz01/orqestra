"""Server-owned connector secret and egress policy contracts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class SecretReference:
    """A server-owned identifier for credentials held outside request data."""

    name: str
    version: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("secret name must be a non-empty string")
        object.__setattr__(self, "name", self.name.strip())
        if self.version is not None:
            if not isinstance(self.version, str) or not self.version.strip():
                raise ValueError("secret version must be non-empty when provided")
            object.__setattr__(self, "version", self.version.strip())


class SecretResolver(Protocol):
    """Server-owned boundary for resolving a secret reference."""

    async def resolve(self, reference: SecretReference) -> Mapping[str, str]:
        ...


@dataclass(frozen=True, slots=True)
class EgressPolicy:
    """Explicit allowlist of server-owned connector targets."""

    allowed_targets: frozenset[str]

    def __post_init__(self) -> None:
        normalized = frozenset(
            target.strip()
            for target in self.allowed_targets
            if isinstance(target, str) and target.strip()
        )
        if not normalized:
            raise ValueError("egress policy must allow at least one target")
        object.__setattr__(self, "allowed_targets", normalized)

    def allows(self, target: str) -> bool:
        return target in self.allowed_targets
