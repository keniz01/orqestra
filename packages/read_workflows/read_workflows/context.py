"""Tenant-scoped context assembly for governed read workflows."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from enum import Enum
from typing import Any, Protocol

from execution_kernel import Principal
from memory_service import MemoryClassification, MemoryRecord
from semantic_catalog import CatalogPolicy, DataSourceMetadata

CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Conservative token estimate for model-bound text.

    shortcut: 4 characters per token, upgrade when a provider tokenizer is
    available.
    """
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def _value_token_estimate(value: Any) -> int:
    """Upper-bound token estimate over the textual content of a value."""
    if isinstance(value, str):
        return estimate_tokens(value)
    if isinstance(value, Enum):
        return estimate_tokens(value.name)
    if is_dataclass(value) and not isinstance(value, type):
        return sum(
            _value_token_estimate(getattr(value, field.name)) for field in fields(value)
        )
    if isinstance(value, Mapping):
        return sum(
            _value_token_estimate(key) + _value_token_estimate(nested)
            for key, nested in value.items()
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return sum(_value_token_estimate(nested) for nested in value)
    return 0


class ContextScopeError(PermissionError):
    """Raised when a context source violates the requested tenant boundary."""


class CatalogReader(Protocol):
    def read(
        self, principal: Principal, policy: CatalogPolicy | None = None
    ) -> tuple[DataSourceMetadata, ...]:
        ...


class MemoryReader(Protocol):
    def retrieve(
        self,
        principal: Principal,
        *,
        scope_id: str,
        classification: MemoryClassification | None = None,
        limit: int = 10,
    ) -> tuple[MemoryRecord, ...]:
        ...


@dataclass(frozen=True, slots=True)
class ContextPolicy:
    """Allowlist and limits applied before context reaches a workflow."""

    catalog: CatalogPolicy = CatalogPolicy()
    max_memory_classification: MemoryClassification = MemoryClassification.INTERNAL
    catalog_limit: int = 10
    memory_limit: int = 10
    total_limit: int = 20
    max_context_tokens: int = 8_192

    def __post_init__(self) -> None:
        if not isinstance(self.catalog, CatalogPolicy):
            raise ValueError("catalog must be a CatalogPolicy")
        if not isinstance(self.max_memory_classification, MemoryClassification):
            raise ValueError(
                "max_memory_classification must be a MemoryClassification"
            )
        if self.catalog_limit < 1:
            raise ValueError("catalog_limit must be positive")
        if self.memory_limit < 1:
            raise ValueError("memory_limit must be positive")
        if self.total_limit < 1:
            raise ValueError("total_limit must be positive")
        if self.max_context_tokens < 1:
            raise ValueError("max_context_tokens must be positive")


@dataclass(frozen=True, slots=True)
class GovernedContext:
    """The bounded, already-filtered context supplied to a read workflow."""

    tenant_id: str
    catalog: tuple[DataSourceMetadata, ...] = ()
    memories: tuple[MemoryRecord, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.tenant_id, str) or not self.tenant_id.strip():
            raise ValueError("tenant_id must be a non-empty string")
        object.__setattr__(self, "catalog", tuple(self.catalog))
        object.__setattr__(self, "memories", tuple(self.memories))
        if any(source.tenant_id != self.tenant_id for source in self.catalog):
            raise ContextScopeError("catalog context crossed the tenant boundary")
        if any(memory.org_id != self.tenant_id for memory in self.memories):
            raise ContextScopeError("memory context crossed the tenant boundary")

    @property
    def size(self) -> int:
        return len(self.catalog) + len(self.memories)

    @property
    def token_estimate(self) -> int:
        """Upper-bound token estimate over the context's textual content."""
        return _value_token_estimate(self)


_MEMORY_CLASSIFICATION_RANK = {
    MemoryClassification.PUBLIC: 0,
    MemoryClassification.INTERNAL: 1,
    MemoryClassification.CONFIDENTIAL: 2,
    MemoryClassification.RESTRICTED: 3,
}


class ContextAssembler:
    """Retrieve policy-filtered catalog facts and authorized memory records."""

    def __init__(
        self,
        catalog: CatalogReader,
        memory: MemoryReader,
    ) -> None:
        self._catalog = catalog
        self._memory = memory

    def assemble(
        self,
        principal: Principal,
        policy: ContextPolicy | None = None,
    ) -> GovernedContext:
        active_policy = policy or ContextPolicy()
        catalog = self._catalog.read(principal, active_policy.catalog)
        if any(source.tenant_id != principal.org_id for source in catalog):
            raise ContextScopeError("catalog context crossed the tenant boundary")
        catalog = tuple(catalog[: min(active_policy.catalog_limit, active_policy.total_limit)])
        token_budget = active_policy.max_context_tokens
        used_tokens = 0
        kept_catalog: list[DataSourceMetadata] = []
        for source in catalog:
            cost = _value_token_estimate(source)
            if used_tokens + cost > token_budget:
                break
            kept_catalog.append(source)
            used_tokens += cost
        catalog = tuple(kept_catalog)
        remaining = max(active_policy.total_limit - len(catalog), 0)
        memories = (
            self._memory.retrieve(
                principal,
                scope_id=principal.org_id,
                limit=min(active_policy.memory_limit, remaining),
            )
            if remaining
            else ()
        )
        if any(memory.org_id != principal.org_id for memory in memories):
            raise ContextScopeError("memory context crossed the tenant boundary")
        kept_memories: list[MemoryRecord] = []
        for memory in memories:
            if (
                _MEMORY_CLASSIFICATION_RANK[memory.classification]
                > _MEMORY_CLASSIFICATION_RANK[active_policy.max_memory_classification]
            ):
                continue
            cost = _value_token_estimate(memory)
            if used_tokens + cost > token_budget:
                break
            kept_memories.append(memory)
            used_tokens += cost
        return GovernedContext(
            tenant_id=principal.org_id,
            catalog=catalog,
            memories=tuple(kept_memories),
        )
