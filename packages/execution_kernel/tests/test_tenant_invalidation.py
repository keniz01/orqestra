from __future__ import annotations

import json
import threading

from execution_kernel import (
    Principal,
    TenantBinding,
    TenantBindingRegistry,
    TenantBindingReconciler,
    TenantBindingInvalidationSubscriber,
    TenantBindingInvalidationManager,
    TenantResolutionError,
    VersionedTenantBindingCache,
)


class _FakeNotify:
    def __init__(self, payload: dict) -> None:
        self.payload = json.dumps(payload)


class _FakeConnection:
    """Minimal stand-in for a psycopg connection supporting LISTEN/NOTIFY."""

    def __init__(self) -> None:
        self.executed: list[str] = []
        self._notifies: list[_FakeNotify] = []
        self.closed = False
        self.autocommit = True

    def execute(self, sql: str, params=None) -> None:
        self.executed.append(sql)

    @property
    def notifies(self) -> list[_FakeNotify]:
        pending = list(self._notifies)
        self._notifies.clear()
        return pending

    def inject_notify(self, payload: dict) -> None:
        self._notifies.append(_FakeNotify(payload))

    def close(self) -> None:
        self.closed = True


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


# ---------------------------------------------------------------------------
# Cache metrics
# ---------------------------------------------------------------------------

def test_cache_records_hits_and_misses():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    cache = VersionedTenantBindingCache(repository, ttl_seconds=5.0)
    principal = Principal("user-1", "org-1")

    stats = cache.cache_stats()
    assert stats["cache_hits"] == 0
    assert stats["cache_misses"] == 0

    # First resolve is a miss (populates cache)
    cache.resolve(principal, "analytics")
    stats = cache.cache_stats()
    assert stats["cache_misses"] == 1
    assert stats["cache_hits"] == 0

    # Second resolve within TTL is a hit
    cache.resolve(principal, "analytics")
    stats = cache.cache_stats()
    assert stats["cache_misses"] == 1
    assert stats["cache_hits"] == 1

    # Invalidate then resolve again -> miss
    cache.invalidate("org-1", "analytics")
    cache.resolve(principal, "analytics")
    stats = cache.cache_stats()
    assert stats["cache_misses"] == 2
    assert stats["cache_hits"] == 1


def test_registry_cache_stats_delegates_to_cache():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)
    principal = Principal("user-1", "org-1")

    registry.resolve(principal, "analytics")
    stats = registry.cache_stats()
    assert stats is not None
    assert stats["cache_misses"] == 1
    assert stats["cache_hits"] == 0


def test_registry_cache_stats_none_for_static_mapping():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    registry = TenantBindingRegistry({("org-1", "analytics"): binding})
    assert registry.cache_stats() is None


# ---------------------------------------------------------------------------
# Invalidation subscriber
# ---------------------------------------------------------------------------

def test_subscriber_invalidates_cache_on_notification():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)
    connection = _FakeConnection()
    factory = lambda: connection

    subscriber = TenantBindingInvalidationSubscriber(factory, registry, poll_interval=0.05)
    subscriber.start()
    try:
        principal = Principal("user-1", "org-1")
        assert registry.resolve(principal, "analytics") is binding

        # Now simulate a binding change notification
        connection.inject_notify({
            "org_id": "org-1",
            "database_id": "analytics",
            "configuration_version": 2,
            "event_type": "binding.updated",
        })

        # Wait for the subscriber to poll and invalidate
        deadline = threading.Event()
        deadline.wait(1.0)

        # Next resolve should be a cache miss (repository called again)
        assert registry.resolve(principal, "analytics") is binding
        assert repository.calls == 2
        assert subscriber.invalidation_stats()["invalidations_total"] == 1
    finally:
        subscriber.stop()


def test_subscriber_ignores_malformed_notification():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)
    connection = _FakeConnection()
    factory = lambda: connection

    subscriber = TenantBindingInvalidationSubscriber(factory, registry, poll_interval=0.05)
    subscriber.start()
    try:
        # Inject garbage payload
        connection.inject_notify({"not": "a valid notification"})
        connection.inject_notify({"org_id": "org-1"})  # missing fields
        connection.inject_notify("not json at all")

        deadline = threading.Event()
        deadline.wait(0.5)

        # Subscriber should still be alive and have processed zero invalidations
        assert subscriber.invalidation_stats()["invalidations_total"] == 0
    finally:
        subscriber.stop()


def test_subscriber_lists_listen_on_channel():
    connection = _FakeConnection()
    factory = lambda: connection

    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)

    subscriber = TenantBindingInvalidationSubscriber(factory, registry, channel="custom_channel")
    subscriber.start()
    try:
        deadline = threading.Event()
        deadline.wait(0.2)
        assert any("LISTEN custom_channel" in sql for sql in connection.executed)
    finally:
        subscriber.stop()


def test_subscriber_unlistens_and_closes_on_stop():
    connection = _FakeConnection()
    factory = lambda: connection

    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)

    subscriber = TenantBindingInvalidationSubscriber(factory, registry)
    subscriber.start()
    subscriber.stop()
    assert connection.closed
    assert any("UNLISTEN" in sql for sql in connection.executed)


def test_subscriber_start_is_idempotent():
    connection = _FakeConnection()
    factory = lambda: connection

    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)

    subscriber = TenantBindingInvalidationSubscriber(factory, registry)
    subscriber.start()
    subscriber.start()  # should not create a second thread
    try:
        deadline = threading.Event()
        deadline.wait(0.1)
    finally:
        subscriber.stop()


# ---------------------------------------------------------------------------
# Reconciler
# ---------------------------------------------------------------------------

def test_reconciler_invalidates_cache_on_events():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)

    events_available = threading.Event()
    events: list[tuple[int, str, str]] = []

    def event_reader() -> list[tuple[int, str, str]]:
        events_available.wait()
        return list(events)

    reconciler = TenantBindingReconciler(registry, event_reader, interval_seconds=0.01)
    reconciler.start()
    try:
        principal = Principal("user-1", "org-1")
        # First resolve caches the binding
        assert registry.resolve(principal, "analytics") is binding
        assert repository.calls == 1

        # Now make events available
        events.append((1, "org-1", "analytics"))
        events_available.set()

        # Wait for reconciler to poll and invalidate
        deadline = threading.Event()
        deadline.wait(0.5)

        # Cache was invalidated, next resolve should be a cache miss
        assert registry.resolve(principal, "analytics") is binding
        assert repository.calls == 2
        assert reconciler.reconciliation_stats()["events_processed_total"] == 1
    finally:
        reconciler.stop()


def test_reconciler_tracks_last_event_id_and_skips_replayed_events():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)

    call_count = 0

    def event_reader() -> list[tuple[int, str, str]]:
        nonlocal call_count
        call_count += 1
        # Always return the same event; reconciler should only process once
        return [(1, "org-1", "analytics")]

    reconciler = TenantBindingReconciler(registry, event_reader, interval_seconds=0.01)
    reconciler.start()
    try:
        deadline = threading.Event()
        deadline.wait(0.05)
        stats = reconciler.reconciliation_stats()
        assert stats["last_event_id"] == 1
        assert stats["events_processed_total"] == 1
    finally:
        reconciler.stop()


def test_reconciler_processes_multiple_events():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)

    def event_reader() -> list[tuple[int, str, str]]:
        return [(1, "org-1", "analytics"), (2, "org-2", "warehouse"), (3, "org-1", "analytics")]

    reconciler = TenantBindingReconciler(registry, event_reader, interval_seconds=0.01)
    reconciler.start()
    try:
        deadline = threading.Event()
        deadline.wait(0.05)
        stats = reconciler.reconciliation_stats()
        assert stats["last_event_id"] == 3
        assert stats["events_processed_total"] == 3
    finally:
        reconciler.stop()


# ---------------------------------------------------------------------------
# Missed-notification recovery
# ---------------------------------------------------------------------------

def test_missed_notification_recovered_by_reconciler():
    """A binding change that the subscriber misses is repaired by the reconciler."""
    binding_v1 = TenantBinding("org-1", "analytics", "postgres", "postgresql://db", configuration_version=1)
    binding_v2 = TenantBinding("org-1", "analytics", "postgres", "postgresql://db", configuration_version=2)
    repository = _Repository(binding_v1)
    registry = TenantBindingRegistry(repository)

    connection = _FakeConnection()
    subscriber = TenantBindingInvalidationSubscriber(lambda: connection, registry)
    subscriber.start()

    missed_events: list[tuple[int, str, str]] = []

    def event_reader() -> list[tuple[int, str, str]]:
        return list(missed_events)

    reconciler = TenantBindingReconciler(registry, event_reader, interval_seconds=0.01)
    reconciler.start()

    try:
        principal = Principal("user-1", "org-1")

        # Prime the cache
        assert registry.resolve(principal, "analytics") is binding_v1
        assert repository.calls == 1

        # Simulate a binding update that the subscriber never sees
        # (e.g. notification was dropped). The reconciler has the event.
        missed_events.append((1, "org-1", "analytics"))

        # Update repository to return v2 (as if the DB was updated externally)
        repository.binding = binding_v2

        # Wait for reconciler to process
        deadline = threading.Event()
        deadline.wait(0.05)

        # Cache was invalidated by reconciler, next resolve fetches v2
        result = registry.resolve(principal, "analytics")
        assert result.configuration_version == 2
        assert repository.calls == 2
        assert reconciler.reconciliation_stats()["events_processed_total"] == 1
    finally:
        subscriber.stop()
        reconciler.stop()


# ---------------------------------------------------------------------------
# Manager lifecycle
# ---------------------------------------------------------------------------

def test_manager_starts_and_stops_both():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)
    connection = _FakeConnection()
    subscriber = TenantBindingInvalidationSubscriber(lambda: connection, registry)
    reconciler = TenantBindingReconciler(registry, lambda: [], interval_seconds=0.01)

    manager = TenantBindingInvalidationManager(subscriber, reconciler)
    manager.start()
    try:
        deadline = threading.Event()
        deadline.wait(0.05)
        stats = manager.stats()
        assert "subscriber" in stats
        assert "reconciler" in stats
    finally:
        manager.stop()
        assert connection.closed


def test_manager_stats_aggregates():
    binding = TenantBinding("org-1", "analytics", "postgres", "postgresql://db")
    repository = _Repository(binding)
    registry = TenantBindingRegistry(repository)
    connection = _FakeConnection()

    def event_reader() -> list[tuple[int, str, str]]:
        return [(1, "org-1", "analytics")]

    subscriber = TenantBindingInvalidationSubscriber(lambda: connection, registry)
    reconciler = TenantBindingReconciler(registry, event_reader, interval_seconds=0.01)
    manager = TenantBindingInvalidationManager(subscriber, reconciler)
    manager.start()
    try:
        deadline = threading.Event()
        deadline.wait(0.05)
        stats = manager.stats()
        assert stats["subscriber"]["invalidations_total"] >= 0
        assert stats["reconciler"]["events_processed_total"] >= 1
    finally:
        manager.stop()
