"""Small dependency-free request observability primitives."""

from __future__ import annotations

from collections import Counter
from threading import Lock
from time import monotonic


class RequestMetrics:
    """Thread-safe counters suitable for structured log and metrics adapters."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._counts: Counter[str] = Counter()
        self._durations: dict[str, float] = {}

    def record(self, route: str, status: int, duration_seconds: float) -> None:
        key = f"{route}:{status}"
        with self._lock:
            self._counts[key] += 1
            self._durations[route] = self._durations.get(route, 0.0) + duration_seconds

    def record_shadow(self, matched: bool) -> None:
        """Count one dual-run shadow comparison outcome."""
        key = "shadow:matched" if matched else "shadow:diverged"
        with self._lock:
            self._counts[key] += 1

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "requests": dict(self._counts),
                "duration_seconds": dict(self._durations),
            }


def request_id(environ: dict[str, object]) -> str:
    value = str(environ.get("HTTP_X_REQUEST_ID", "")).strip()
    if value and len(value) <= 128 and all(
        character.isalnum() or character in "-._" for character in value
    ):
        return value
    import uuid

    return uuid.uuid4().hex


def started() -> float:
    return monotonic()
