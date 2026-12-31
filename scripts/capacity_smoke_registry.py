"""Capacity smoke tests for the dynamic tenant registry cache.

Measures binding lookup latency, cache hit/miss rates, and invalidation
propagation at 10, 100, and 1,000 synthetic bindings. Uses a fake repository
to isolate registry behavior from external service latency. The goal is to
expose scaling behavior, not to claim laptop hardware represents production
capacity.
"""

from __future__ import annotations

import argparse
import statistics
import time
from dataclasses import dataclass

from execution_kernel import (
    Principal,
    TenantBinding,
    TenantBindingRegistry,
    TenantResolutionError,
)


@dataclass(frozen=True, slots=True)
class _FakeRepository:
    bindings: dict[tuple[str, str], TenantBinding]
    calls: int = 0

    def get_binding(self, principal, database_id):
        object.__setattr__(self, "calls", self.calls + 1)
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


def _time_resolve(
    registry: TenantBindingRegistry,
    principal: Principal,
    database_id: str,
    iterations: int,
) -> tuple[float, int]:
    """Return (total_seconds, repository_calls) for repeated resolves."""
    start = time.monotonic()
    for _ in range(iterations):
        registry.resolve(principal, database_id)
    elapsed = time.monotonic() - start
    return elapsed, registry.cache_stats()["cache_misses"]


def measure_scale(
    tenant_count: int,
    databases_per_tenant: int,
    iterations_per_binding: int,
) -> dict:
    bindings = {}
    for t in range(tenant_count):
        org_id = f"org-{t:04d}"
        for d in range(databases_per_tenant):
            database_id = f"db-{d:04d}"
            bindings[(org_id, database_id)] = _make_binding(org_id, database_id)

    repository = _FakeRepository(bindings=bindings)
    registry = TenantBindingRegistry(repository)

    # Prime all caches
    for (org_id, database_id), binding in bindings.items():
        registry.resolve(Principal("user", org_id), database_id)

    # Warm cache hit measurement
    hits = 0
    misses = 0
    hit_durations = []
    miss_durations = []

    for (org_id, database_id) in bindings:
        principal = Principal("user", org_id)
        start = time.monotonic()
        registry.resolve(principal, database_id)
        hit_durations.append(time.monotonic() - start)
        hits += 1

    stats_before = registry.cache_stats()

    # Cold cache: invalidate all and measure misses
    for (org_id, database_id) in bindings:
        registry.invalidate(org_id, database_id)

    for (org_id, database_id) in bindings:
        principal = Principal("user", org_id)
        start = time.monotonic()
        registry.resolve(principal, database_id)
        miss_durations.append(time.monotonic() - start)
        misses += 1

    stats_after = registry.cache_stats()

    return {
        "tenant_count": tenant_count,
        "database_count": tenant_count * databases_per_tenant,
        "binding_count": len(bindings),
        "cache_hits": stats_before["cache_hits"],
        "cache_misses": stats_before["cache_misses"],
        "hit_mean_ms": statistics.mean(hit_durations) * 1000,
        "hit_p95_ms": _percentile(hit_durations, 0.95) * 1000,
        "miss_mean_ms": statistics.mean(miss_durations) * 1000,
        "miss_p95_ms": _percentile(miss_durations, 0.95) * 1000,
        "repository_calls": stats_after["cache_misses"] - stats_before["cache_misses"],
    }


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))
    return ordered[index]


def measure_invalidation_propagation(tenant_count: int) -> dict:
    """Measure how quickly invalidation propagates across bindings."""
    bindings = {
        (f"org-{t:04d}", "analytics"): _make_binding(f"org-{t:04d}", "analytics")
        for t in range(tenant_count)
    }
    repository = _FakeRepository(bindings=bindings)
    registry = TenantBindingRegistry(repository)

    # Prime all caches
    for (org_id, _) in bindings:
        registry.resolve(Principal("user", org_id), "analytics")

    start = time.monotonic()
    for (org_id, _) in bindings:
        registry.invalidate(org_id, "analytics")
    invalidation_seconds = time.monotonic() - start

    # Verify all invalidated (next resolve is a miss)
    for (org_id, _) in bindings:
        registry.resolve(Principal("user", org_id), "analytics")

    stats = registry.cache_stats()
    return {
        "tenant_count": tenant_count,
        "invalidation_seconds": invalidation_seconds,
        "invalidation_per_binding_ms": (invalidation_seconds / tenant_count) * 1000,
        "cache_misses_after_invalidation": stats["cache_misses"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scales",
        nargs="+",
        type=int,
        default=[10, 100, 1000],
        help="Tenant counts to measure",
    )
    args = parser.parse_args()

    print("=== Capacity Smoke: Dynamic Tenant Registry ===\n")
    print(f"{'tenants':>8} {'bindings':>10} {'hit_mean_ms':>13} {'hit_p95_ms':>13} {'miss_mean_ms':>14} {'miss_p95_ms':>14} {'repo_calls':>11}")
    print("-" * 90)

    for scale in args.scales:
        result = measure_scale(scale, databases_per_tenant=1, iterations_per_binding=100)
        print(
            f"{result['tenant_count']:>8} {result['binding_count']:>10} "
            f"{result['hit_mean_ms']:>13.4f} {result['hit_p95_ms']:>13.4f} "
            f"{result['miss_mean_ms']:>14.4f} {result['miss_p95_ms']:>14.4f} "
            f"{result['repository_calls']:>11}"
        )

    print("\n=== Invalidation Propagation ===\n")
    print(f"{'tenants':>8} {'invalidation_s':>16} {'per_binding_ms':>16} {'cache_misses':>14}")
    print("-" * 60)

    for scale in args.scales:
        result = measure_invalidation_propagation(scale)
        print(
            f"{result['tenant_count']:>8} {result['invalidation_seconds']:>16.6f} "
            f"{result['invalidation_per_binding_ms']:>16.4f} "
            f"{result['cache_misses_after_invalidation']:>14}"
        )

    print("\nCapacity smoke complete.")


if __name__ == "__main__":
    main()
