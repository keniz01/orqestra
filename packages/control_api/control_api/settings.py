"""Server-owned environment and secret-file settings.

A value supplied through ``<NAME>_FILE`` is authoritative: approved
secret-file injection cannot be silently overridden by a weaker plain
environment copy. The plain environment variable remains the fallback when
no secret file is configured, and an empty secret file falls through to it
rather than blanking a setting.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from memory_service import (
    EmbeddingProvider,
    OllamaEmbeddingProvider,
    OpenAIEmbeddingProvider,
)

_PRODUCTION_ENVIRONMENTS = frozenset({"prod", "production"})


def read_setting(name: str) -> str:
    """Read a setting, preferring its secret file over the environment."""
    file_name = os.getenv(f"{name}_FILE")
    if file_name:
        file_value = Path(file_name).read_text(encoding="utf-8").strip()
        if file_value:
            return file_value
    env_value = os.getenv(name)
    return env_value.strip() if env_value is not None and env_value.strip() else ""


def required_setting(name: str, *, default: str | None = None) -> str:
    """Read a setting that must be present unless a default is supplied."""
    value = read_setting(name)
    if value:
        return value
    if default is not None:
        return default
    raise ValueError(f"{name} is required.")


def is_production_environment() -> bool:
    return read_setting("ORQESTRA_ENVIRONMENT").lower() in _PRODUCTION_ENVIRONMENTS


WORKFLOW_BACKENDS = frozenset({"legacy", "shadow", "temporal"})

_DEFAULT_TEMPORAL_TASK_QUEUE = "orqestra-governed-read"


@dataclass(frozen=True)
class TemporalSettings:
    """Server-owned Temporal wiring; ``legacy`` keeps the custom engine."""

    backend: str
    address: str
    namespace: str
    task_queue: str = _DEFAULT_TEMPORAL_TASK_QUEUE
    api_key: str | None = None
    tls: bool = False

    @property
    def enabled(self) -> bool:
        return self.backend != "legacy"


def temporal_settings_from_environment() -> TemporalSettings:
    """Construct Temporal settings, failing closed on unknown backends."""
    backend = required_setting(
        "ORQESTRA_WORKFLOW_BACKEND", default="legacy"
    ).lower()
    if backend not in WORKFLOW_BACKENDS:
        raise ValueError("ORQESTRA_WORKFLOW_BACKEND is not allowlisted.")
    if backend == "legacy":
        return TemporalSettings(
            backend=backend,
            address="",
            namespace=required_setting(
                "ORQESTRA_TEMPORAL_NAMESPACE", default="default"
            ),
        )
    tls_value = required_setting("ORQESTRA_TEMPORAL_TLS", default="false").lower()
    if tls_value not in {"true", "false", "1", "0"}:
        raise ValueError("ORQESTRA_TEMPORAL_TLS must be a boolean.")
    api_key = read_setting("ORQESTRA_TEMPORAL_API_KEY") or None
    tls = tls_value in {"true", "1"}
    if is_production_environment() and not tls and api_key is None:
        raise ValueError(
            "ORQESTRA_TEMPORAL_TLS or ORQESTRA_TEMPORAL_API_KEY is required "
            "in production."
        )
    return TemporalSettings(
        backend=backend,
        address=required_setting(
            "ORQESTRA_TEMPORAL_ADDRESS", default="localhost:7233"
        ),
        namespace=required_setting("ORQESTRA_TEMPORAL_NAMESPACE", default="default"),
        task_queue=required_setting(
            "ORQESTRA_TEMPORAL_TASK_QUEUE", default=_DEFAULT_TEMPORAL_TASK_QUEUE
        ),
        api_key=api_key,
        tls=tls,
    )


def embedding_provider_from_environment() -> EmbeddingProvider | None:
    """Construct the configured embedding provider, or None when disabled."""
    provider = required_setting("ORQESTRA_EMBEDDING_PROVIDER", default="none")
    if provider == "none":
        if is_production_environment():
            raise ValueError("ORQESTRA_EMBEDDING_PROVIDER is required in production.")
        return None
    if provider == "ollama":
        return OllamaEmbeddingProvider(
            endpoint=required_setting(
                "ORQESTRA_EMBEDDING_ENDPOINT",
                default="http://localhost:11434/v1/embeddings",
            ),
            model=required_setting(
                "ORQESTRA_EMBEDDING_MODEL",
                default="qwen3-embedding:4b",
            ),
            timeout_seconds=float(
                required_setting("ORQESTRA_EMBEDDING_TIMEOUT", default="30")
            ),
            max_input_chars=int(
                required_setting("ORQESTRA_EMBEDDING_MAX_INPUT_CHARS", default="12000")
            ),
        )
    if provider != "openai":
        raise ValueError("ORQESTRA_EMBEDDING_PROVIDER is not allowlisted.")
    return OpenAIEmbeddingProvider(
        required_setting("ORQESTRA_EMBEDDING_API_KEY"),
        endpoint=required_setting(
            "ORQESTRA_EMBEDDING_ENDPOINT",
            default="https://api.openai.com/v1/embeddings",
        ),
        timeout_seconds=float(
            required_setting("ORQESTRA_EMBEDDING_TIMEOUT", default="10")
        ),
        max_input_chars=int(
            required_setting("ORQESTRA_EMBEDDING_MAX_INPUT_CHARS", default="12000")
        ),
    )
