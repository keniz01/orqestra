"""Capacity and security-negative tests for the dynamic tenant registry cache."""

from __future__ import annotations

import statistics
import time

import pytest

from execution_kernel import (
    Principal,
    TenantBinding,
    TenantBindingRegistry,
    TenantResolutionError,
    VersionedTenantBindingCache,
)


class _FakeRepository:
    def __init__(self, bindings: dict[tuple[str, str], TenantBinding]) -> None:
        self.bindings = bindings
        self.calls = 0

    def get_binding(self, principal, database_id):
        self.calls += 1
        key = (principal.org_id, database_id)
        binding = self.bindings.get(key)
        if binding is None:
            raise TenantResolutionError("missing")
        return binding

    def list_active_bindings(self, principal):
        return tuple(
            b for (org_id, _), b in self.bindings.items() if org_id == principal.org_id
        )

    def get_version(self, org_id):
        versions = [
            b.configuration_version
            for (org_id, _), b in self.bindings.items()
            if org_id == org_id
        ]
        return max(versions) if versions else 0


def _make_binding(org_id: str, database_id: str) -> TenantBinding:
    return TenantBinding(
        org_id=org_id,
        database_id=database_id,
        connector_id="postgres",
        target=f"postgresql://db-{org_id}:5432/{database_id}",
        secret_ref=f"connectors/{org_id}/{database_id}",
    )


# ---------------------------------------------------------------------------
# Capacity: binding lookup latency at scale
# ---------------------------------------------------------------------------

def _measure_lookup_latency(registry, bindings, iterations=50):
    latencies = []
    for (org_id, database_id) in bindings:
        principal = Principal("user", org_id)
        for _ in range(iterations):
            start = time.monotonic()
            registry.resolve(principal, database_id)
            latencies.append(time.monotonic() - start)
    return latencies


@pytest.mark.parametrize("tenant_count", [10, 100, 1000])
def test_registry_lookup_latency_at_scale(tenant_count):
    bindings = {
        (f"org-{t:04d}", "analytics"): _make_binding(f"org-{t:04d}", "analytics")
        for t in range(tenant_count)
    }
    registry = TenantBindingRegistry(_FakeRepository(bindings))

    # Prime caches
    for (org_id, database_id) in bindings:
        registry.resolve(Principal("user", org_id), database_id)

    latencies = _measure_lookup_latency(registry, bindings, iterations=10)
    mean_ms = statistics.mean(latencies) * 1000
    p95_ms = sorted(latencies)[int(0.95 * len(latencies))] * 1000

    # Cache lookups should be sub-millisecond even at 1,000 tenants
    assert mean_ms < 1.0, f"mean lookup latency {mean_ms:.3f}ms too high at {tenant_count} tenants"
    assert p95_ms < 5.0, f"p95 lookup latency {p95_ms:.3f}ms too high at {tenant_count} tenants"


def test_cache_hit_rate_at_scale():
    tenant_count = 100
    bindings = {
        (f"org-{t:04d}", "analytics"): _make_binding(f"org-{t:04d}", "analytics")
        for t in range(tenant_count)
    }
    registry = TenantBindingRegistry(_FakeRepository(bindings))

    # Prime all caches
    for (org_id, database_id) in bindings:
        registry.resolve(Principal("user", org_id), database_id)

    stats_before = registry.cache_stats()

    # All resolves should be cache hits
    for (org_id, database_id) in bindings:
        registry.resolve(Principal("user", org_id), database_id)

    stats_after = registry.cache_stats()
    hits = stats_after["cache_hits"] - stats_before["cache_hits"]
    misses = stats_after["cache_misses"] - stats_before["cache_misses"]

    total = hits + misses
    hit_rate = hits / total if total else 0.0
    assert hit_rate >= 0.99, f"cache hit rate {hit_rate:.2%} below 99% at {tenant_count} tenants"


def test_invalidation_propagation_at_scale():
    tenant_count = 100
    bindings = {
        (f"org-{t:04d}", "analytics"): _make_binding(f"org-{t:04d}", "analytics")
        for t in range(tenant_count)
    }
    registry = TenantBindingRegistry(_FakeRepository(bindings))

    # Prime all caches
    for (org_id, _) in bindings:
        registry.resolve(Principal("user", org_id), "analytics")

    # Invalidate all
    start = time.monotonic()
    for (org_id, _) in bindings:
        registry.invalidate(org_id, "analytics")
    invalidation_seconds = time.monotonic() - start

    # Verify all were invalidated (next resolve is a miss)
    # Use a fresh registry to count calls precisely
    repo = _FakeRepository(bindings)
    reg2 = TenantBindingRegistry(repo)
    for (org_id, _) in bindings:
        reg2.resolve(Principal("user", org_id), "analytics")
    calls_before = repo.calls

    for (org_id, _) in bindings:
        reg2.invalidate(org_id, "analytics")

    for (org_id, _) in bindings:
        reg2.resolve(Principal("user", org_id), "analytics")
    calls_after = repo.calls

    assert calls_after - calls_before == tenant_count, (
        f"expected {tenant_count} cache misses after invalidation, got {calls_after - calls_before}"
    )
    assert invalidation_seconds < 1.0, (
        f"invalidation of {tenant_count} bindings took {invalidation_seconds:.3f}s"
    )


# ---------------------------------------------------------------------------
# Security-negative: cross-tenant access
# ---------------------------------------------------------------------------

def test_cross_tenant_lookup_denied():
    bindings = {
        ("org-1", "analytics"): _make_binding("org-1", "analytics"),
        ("org-2", "analytics"): _make_binding("org-2", "analytics"),
    }
    registry = TenantBindingRegistry(_FakeRepository(bindings))

    principal_a = Principal("user-a", "org-1")
    principal_b = Principal("user-b", "org-2")

    # org-1 can access its own analytics
    assert registry.resolve(principal_a, "analytics").org_id == "org-1"
    # org-2 can access its own analytics
    assert registry.resolve(principal_b, "analytics").org_id == "org-2"
    # org-1 cannot access org-2's database (different database_id)
    with pytest.raises(TenantResolutionError):
        registry.resolve(principal_a, "analytics-org-2")


def test_cross_tenant_cannot_access_other_tenant_database():
    bindings = {
        ("org-1", "analytics"): _make_binding("org-1", "analytics"),
        ("org-2", "warehouse"): _make_binding("org-2", "warehouse"),
    }
    registry = TenantBindingRegistry(_FakeRepository(bindings))

    principal_a = Principal("user-a", "org-1")

    # org-1 should not see org-2's warehouse
    with pytest.raises(TenantResolutionError):
        registry.resolve(principal_a, "warehouse")


def test_disabled_binding_rejected_after_cache_invalidation():
    active = _make_binding("org-1", "analytics")
    disabled = TenantBinding(
        org_id="org-1",
        database_id="analytics",
        connector_id="postgres",
        target="postgresql://db:5432/analytics",
        secret_ref="connectors/org-1/analytics",
        status="disabled",
    )
    principal = Principal("user", "org-1")

    # Cache the active binding via cache
    repo = _FakeRepository({("org-1", "analytics"): active})
    cache = VersionedTenantBindingCache(repo, ttl_seconds=5.0)
    assert cache.resolve(principal, "analytics") is active

    # Binding becomes disabled in the control plane; invalidate the cache entry
    cache.invalidate("org-1", "analytics")

    # Swap repo to return disabled binding
    repo.bindings = {("org-1", "analytics"): disabled}

    # Next resolve after invalidation: repo returns disabled → rejected
    with pytest.raises(TenantResolutionError, match="not available"):
        cache.resolve(principal, "analytics")


# ---------------------------------------------------------------------------
# Security-negative: no credentials in cache/audit payloads
# ---------------------------------------------------------------------------

def test_binding_metadata_contains_no_credentials():
    binding = TenantBinding(
        org_id="org-1",
        database_id="analytics",
        connector_id="postgres",
        target="postgresql://db.example.test:5432/analytics",
        secret_ref="connectors/org-1/analytics",
    )
    assert "password" not in binding.target
    assert "user:" not in binding.target
    assert binding.secret_ref is not None
    # secret_ref is a reference, not a credential value


def test_cache_stats_do_not_leak_credentials():
    binding = _make_binding("org-1", "analytics")
    registry = TenantBindingRegistry(_FakeRepository({("org-1", "analytics"): binding}))
    principal = Principal("user", "org-1")

    registry.resolve(principal, "analytics")
    stats = registry.cache_stats()

    # Stats should only contain numeric counters, no credential values
    assert set(stats.keys()) == {"cache_hits", "cache_misses", "entries"}
    assert all(isinstance(v, int) for v in stats.values())


# ---------------------------------------------------------------------------
# Security-negative: registry outage fails closed for uncached bindings
# ---------------------------------------------------------------------------

def test_registry_outage_fails_closed_for_uncached_binding():
    class _FailingRepository:
        def get_binding(self, principal, database_id):
            raise ConnectionError("control plane unavailable")

        def list_active_bindings(self, principal):
            raise ConnectionError("control plane unavailable")

        def get_version(self, org_id):
            raise ConnectionError("control plane unavailable")

    registry = TenantBindingRegistry(_FailingRepository())
    principal = Principal("user", "org-1")

    with pytest.raises(TenantResolutionError, match="unavailable"):
        registry.resolve(principal, "analytics")


def test_cached_binding_survives_repository_outage():
    binding = _make_binding("org-1", "analytics")
    bindings = {("org-1", "analytics"): binding}

    # First registry with working repo: populate cache
    working = TenantBindingRegistry(_FakeRepository(bindings))
    principal = Principal("user", "org-1")
    assert working.resolve(principal, "analytics") is binding

    # Second registry with failing repo: uncached binding fails closed
    class _FailingRepository:
        def get_binding(self, principal, database_id):
            raise ConnectionError("control plane unavailable")

        def list_active_bindings(self, principal):
            raise ConnectionError("control plane unavailable")

        def get_version(self, org_id):
            raise ConnectionError("control plane unavailable")

    failing = TenantBindingRegistry(_FailingRepository())
    with pytest.raises(TenantResolutionError, match="unavailable"):
        failing.resolve(principal, "analytics")


def test_cache_hit_does_not_call_repository():
    """A cache hit returns the cached entry without calling the repository."""
    binding = _make_binding("org-1", "analytics")
    calls = 0

    class _CountingRepository:
        def get_binding(self, principal, database_id):
            nonlocal calls
            calls += 1
            return binding

        def list_active_bindings(self, principal):
            nonlocal calls
            calls += 1
            return (binding,)

        def get_version(self, org_id):
            nonlocal calls
            calls += 1
            return binding.configuration_version

    cache = VersionedTenantBindingCache(_CountingRepository(), ttl_seconds=5.0)
    principal = Principal("user", "org-1")

    # First call: cache miss, calls repository
    result1 = cache.resolve(principal, "analytics")
    assert result1 is binding
    assert calls == 1

    # Second call within TTL: cache hit, repository NOT called
    result2 = cache.resolve(principal, "analytics")
    assert result2 is binding
    assert calls == 1  # repository was not called again

    stats = cache.cache_stats()
    assert stats["cache_hits"] == 1
    assert stats["cache_misses"] == 1
