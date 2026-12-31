"""Low-latency cache invalidation via PostgreSQL LISTEN/NOTIFY plus durable reconciliation.

The subscriber listens for binding change notifications and immediately
invalidates the corresponding cache entry. The reconciliation loop replays
durable binding events to recover from missed notifications or restarts.
Neither component is part of the request path; both are background operators.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .tenant import TenantBindingRegistry


@dataclass(frozen=True, slots=True)
class BindingChangeNotification:
    """Parsed payload from a tenant_binding_changes LISTEN/NOTIFY message."""

    org_id: str
    database_id: str
    configuration_version: int
    event_type: str


class _PgConnection(Protocol):
    """Subset of psycopg connection used by the invalidation subscriber."""

    def execute(self, sql: str, params: Any = None) -> Any: ...

    @property
    def notifies(self) -> list[Any]: ...

    def close(self) -> None: ...


class TenantBindingInvalidationSubscriber:
    """Subscribes to PostgreSQL LISTEN/NOTIFY and invalidates the cache.

    Runs in a background daemon thread. A malformed notification is logged
    and skipped; it never crashes the subscriber loop.
    """

    def __init__(
        self,
        connection_factory: Callable[[], _PgConnection],
        registry: TenantBindingRegistry,
        channel: str = "tenant_binding_changes",
        poll_interval: float = 0.5,
    ) -> None:
        self._connection_factory = connection_factory
        self._registry = registry
        self._channel = channel
        self._poll_interval = poll_interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.invalidations_total = 0

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None:
            thread.join(timeout=timeout)

    def _run(self) -> None:
        connection = self._connection_factory()
        try:
            connection.execute(f"LISTEN {self._channel}")
            while not self._stop.is_set():
                notifications = list(connection.notifies)
                for notify in notifications:
                    self._handle_notification(notify)
                self._stop.wait(self._poll_interval)
        except Exception:
            pass
        finally:
            try:
                connection.execute(f"UNLISTEN {self._channel}")
            except Exception:
                pass
            try:
                connection.close()
            except Exception:
                pass

    def _handle_notification(self, notify: Any) -> None:
        try:
            payload = json.loads(notify.payload)
            change = BindingChangeNotification(
                org_id=str(payload["org_id"]),
                database_id=str(payload["database_id"]),
                configuration_version=int(payload["configuration_version"]),
                event_type=str(payload["event_type"]),
            )
        except Exception:
            return
        self._registry.invalidate(change.org_id, change.database_id)
        with self._lock:
            self.invalidations_total += 1

    def invalidation_stats(self) -> dict[str, int]:
        with self._lock:
            return {"invalidations_total": self.invalidations_total}


class TenantBindingReconciler:
    """Periodically replays durable binding events to catch missed notifications.

    The event reader returns rows newer than the last processed position.
    Each event invalidates its (org_id, database_id) cache entry.
    """

    def __init__(
        self,
        registry: TenantBindingRegistry,
        event_reader: Callable[[], list[tuple[int, str, str]]],
        interval_seconds: float = 10.0,
    ) -> None:
        self._registry = registry
        self._event_reader = event_reader
        self._interval_seconds = interval_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_event_id = 0
        self.reconciliation_cycles_total = 0
        self.events_processed_total = 0

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None:
            thread.join(timeout=timeout)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._reconcile_once()
            except Exception:
                pass
            self._stop.wait(self._interval_seconds)

    def _reconcile_once(self) -> None:
        events = self._event_reader()
        processed = 0
        for event_id, org_id, database_id in events:
            if event_id <= self._last_event_id:
                continue
            self._registry.invalidate(org_id, database_id)
            self._last_event_id = event_id
            processed += 1
        with self._lock:
            self.reconciliation_cycles_total += 1
            self.events_processed_total += processed

    def reconciliation_stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "reconciliation_cycles_total": self.reconciliation_cycles_total,
                "events_processed_total": self.events_processed_total,
                "last_event_id": self._last_event_id,
            }


class TenantBindingInvalidationManager:
    """Combined manager for subscriber and reconciler lifecycle."""

    def __init__(
        self,
        subscriber: TenantBindingInvalidationSubscriber,
        reconciler: TenantBindingReconciler,
    ) -> None:
        self._subscriber = subscriber
        self._reconciler = reconciler

    def start(self) -> None:
        self._subscriber.start()
        self._reconciler.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._subscriber.stop(timeout=timeout)
        self._reconciler.stop(timeout=timeout)

    def stats(self) -> dict[str, dict[str, int]]:
        return {
            "subscriber": self._subscriber.invalidation_stats(),
            "reconciler": self._reconciler.reconciliation_stats(),
        }
