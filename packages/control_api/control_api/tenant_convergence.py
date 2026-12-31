"""Durable polling reconciliation for tenant binding caches."""

from __future__ import annotations

from threading import Event, Lock, Thread
from time import monotonic
from collections.abc import Callable, Iterable

from execution_kernel import (
    BindingEventReader,
    TenantBindingRegistry,
)


class TenantBindingConvergence:
    """Repair cache state from durable events; notifications may be added later."""

    def __init__(
        self,
        registry: TenantBindingRegistry,
        event_reader: BindingEventReader,
        org_ids: Callable[[], Iterable[str]],
        *,
        interval_seconds: float = 5.0,
        observer: Callable[[str], None] | None = None,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        self._registry = registry
        self._events = event_reader
        self._org_ids = org_ids
        self._interval = interval_seconds
        self._observer = observer
        self._stop = Event()
        self._thread: Thread | None = None
        self._lock = Lock()
        self._last_success = 0.0
        self._last_error: str | None = None
        self._event_ids: dict[str, int] = {}

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self._stop.clear()
            self._thread = Thread(target=self._run, name="tenant-binding-reconciler", daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=max(1.0, self._interval * 2))
        self._thread = None

    def reconcile_once(self) -> None:
        for org_id in self._org_ids():
            event_id = self._event_ids.get(org_id, 0)
            for event in self._events.events_since(org_id, event_id):
                self._registry.apply_event(event)
                if self._observer is not None:
                    self._observer("event_applied")
                event_id = max(event_id, event.event_id)
            self._event_ids[org_id] = event_id
        with self._lock:
            self._last_success = monotonic()
            self._last_error = None
        if self._observer is not None:
            self._observer("reconciliation_succeeded")

    def check_ready(self) -> bool:
        with self._lock:
            return self._last_error is None and (
                self._thread is None or self._last_success > 0
            )

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.reconcile_once()
            except Exception as exc:
                with self._lock:
                    self._last_error = type(exc).__name__
                if self._observer is not None:
                    self._observer("reconciliation_failed")
            self._stop.wait(self._interval)
