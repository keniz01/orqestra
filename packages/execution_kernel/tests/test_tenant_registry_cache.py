from __future__ import annotations

import pytest

from execution_kernel import (
    Principal,
    TenantBinding,
    TenantBindingRegistry,
    TenantResolutionError,
)


class _Repository:
    def __init__(self, binding: TenantBinding) -> None:
        self.binding = binding
        self.calls = 0

    def get_binding(self, principal, database_id):
        self.calls += 1
        if principal.org_id != self.binding.org_id or database_id != self.binding.database_id:
            raise TenantResolutionError("missing")
        return self.binding

    def list_active_bindings(self, principal):
        return (self.binding,) if principal.org_id == self.binding.org_id else ()

    def get_version(self, org_id):
        return self.binding.configuration_version if org_id == self.binding.org_id else 0


def test_repository_backed_registry_caches_by_tenant_and_database():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)
    principal = Principal("user-1", "org-1")

    assert registry.resolve(principal, "analytics") is binding
    assert registry.resolve(principal, "analytics") is binding
    assert repository.calls == 1


def test_repository_backed_registry_rejects_disabled_bindings_and_other_tenants():
    binding = TenantBinding(
        "org-1", "analytics", "postgres", "postgresql://db", status="disabled"
    )
    registry = TenantBindingRegistry(_Repository(binding))

    with pytest.raises(TenantResolutionError):
        registry.resolve(Principal("user-1", "org-1"), "analytics")
    with pytest.raises(TenantResolutionError):
        registry.resolve(Principal("user-2", "org-2"), "analytics")
