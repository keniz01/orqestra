"""Sync bridge to a Temporal client owned by a dedicated event-loop thread.

The control application is synchronous (WSGI bridged from ASGI threads), while
``temporalio`` is async. A single background loop owns the connected client;
caller threads submit coroutines and wait for results. Connection failures
surface on first use and in :meth:`TemporalRuntime.ready` — never as a
success-shaped fallback.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Coroutine, Sequence
from concurrent.futures import Future
from datetime import timedelta
from typing import Any

from execution_kernel import Principal
from read_workflows import ReadPlanStep
from temporalio.client import Client, ScheduleAction, ScheduleOverlapPolicy

from .settings import TemporalSettings

_LOGGER = logging.getLogger(__name__)


class TemporalRuntimeUnavailableError(RuntimeError):
    """Raised when no Temporal client connection is available."""


_ClientFactory = Callable[[], Coroutine[Any, Any, Client]]


class TemporalRuntime:
    """Own the Temporal client lifecycle for shadow/temporal backends."""

    def __init__(
        self,
        settings: TemporalSettings,
        *,
        client_factory: _ClientFactory | None = None,
        connect_timeout_seconds: float = 30.0,
        call_timeout_seconds: float = 300.0,
    ) -> None:
        if not settings.enabled:
            raise ValueError("TemporalRuntime requires a non-legacy backend")
        _LOGGER.info(
            "temporal_runtime_configured address=%s tls=%s ca=%s",
            settings.address,
            settings.tls,
            settings.tls_ca is not None,
        )
        self._factory = client_factory or (lambda: self._connect(settings))
        self._connect_timeout = connect_timeout_seconds
        self._call_timeout = call_timeout_seconds
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._client: Client | None = None
        self._connect_error: BaseException | None = None

    @staticmethod
    async def _connect(settings: TemporalSettings) -> Client:
        return await Client.connect(
            settings.address,
            namespace=settings.namespace,
            api_key=settings.api_key,
            tls=settings.tls_config,
        )

    def ready(self) -> bool:
        """Attempt a lazy connection, then report whether it is usable."""
        try:
            self._ensure_loop()
        except Exception:
            return False
        with self._lock:
            return (
                self._client is not None
                and self._connect_error is None
                and self._loop is not None
                and self._loop.is_running()
                and self._thread is not None
                and self._thread.is_alive()
            )

    def run_workflow(
        self, principal: Principal, workflow_id: str, steps: Sequence[ReadPlanStep]
    ):
        """Start one governed read workflow and wait for its outcome.

        Returns the ``GovernedWorkflowOutcome``; workflow failures raise
        (callers map them to an explicit FAILED outcome).
        """
        from temporal_workflows import start_governed_read_workflow

        async def _run():
            client = self._require_client()
            handle = await start_governed_read_workflow(
                client,
                principal=principal,
                workflow_id=workflow_id,
                steps=tuple(steps),
            )
            return await handle.result()

        return self._submit(_run)

    def create_schedule(
        self,
        schedule_id: str,
        action: ScheduleAction,
        *,
        cron: str,
        time_zone: str,
        overlap: ScheduleOverlapPolicy = ScheduleOverlapPolicy.SKIP,
        catchup_window: timedelta | None = None,
    ) -> None:
        """Create one Temporal Schedule that starts the given workflow action."""
        from temporalio.client import Schedule, SchedulePolicy, ScheduleSpec

        async def _create() -> None:
            client = self._require_client()
            await client.create_schedule(
                schedule_id,
                Schedule(
                    action=action,
                    spec=ScheduleSpec(
                        cron_expressions=[cron], time_zone_name=time_zone
                    ),
                    policy=SchedulePolicy(
                        overlap=overlap, catchup_window=catchup_window
                    ),
                ),
            )

        self._submit(_create)

    def pause_schedule(self, schedule_id: str) -> None:
        async def _pause() -> None:
            handle = self._require_client().get_schedule_handle(schedule_id)
            await handle.pause()

        self._submit(_pause)

    def resume_schedule(self, schedule_id: str) -> None:
        async def _resume() -> None:
            handle = self._require_client().get_schedule_handle(schedule_id)
            await handle.unpause()

        self._submit(_resume)

    def delete_schedule(self, schedule_id: str) -> None:
        async def _delete() -> None:
            handle = self._require_client().get_schedule_handle(schedule_id)
            await handle.delete()

        self._submit(_delete)

    def cancel(self, org_id: str, workflow_id: str) -> None:
        from temporal_workflows import temporal_workflow_id

        async def _cancel() -> None:
            client = self._require_client()
            handle = client.get_workflow_handle(
                temporal_workflow_id(org_id, workflow_id)
            )
            await handle.cancel()

        self._submit(_cancel)

    def close(self) -> None:
        with self._lock:
            loop, thread = self._loop, self._thread
            self._loop = self._thread = None
            self._client = None
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=10)

    def _require_client(self) -> Client:
        if self._client is None:
            raise TemporalRuntimeUnavailableError(
                "Temporal client is not connected."
            )
        return self._client

    def _submit(
        self, factory: Callable[[], Coroutine[Any, Any, Any]]
    ) -> Any:
        # Build the coroutine only after the connection succeeds, so a
        # connection failure never leaks an un-awaited coroutine.
        loop = self._ensure_loop()
        future: Future[Any] = asyncio.run_coroutine_threadsafe(factory(), loop)
        return future.result(timeout=self._call_timeout)

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._loop.is_running():
                # Connect lazily on first use; surface failure to the caller.
                if self._connect_error is not None:
                    raise TemporalRuntimeUnavailableError(
                        "Temporal client connection failed."
                    ) from self._connect_error
                return self._loop
            loop = asyncio.new_event_loop()
            thread = threading.Thread(
                target=loop.run_forever,
                name="orqestra-temporal-runtime",
                daemon=True,
            )
            self._loop, self._thread = loop, thread
            thread.start()
            connect_future: Future[Client] = asyncio.run_coroutine_threadsafe(
                self._factory(), loop
            )
            try:
                self._client = connect_future.result(
                    timeout=self._connect_timeout
                )
                self._connect_error = None
            except BaseException as exc:  # noqa: BLE001 - surfaced immediately
                self._connect_error = exc
                loop.call_soon_threadsafe(loop.stop)
                thread.join(timeout=10)
                self._loop = self._thread = None
                raise TemporalRuntimeUnavailableError(
                    "Temporal client connection failed."
                ) from exc
            return loop
