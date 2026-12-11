"""Server-owned environment and secret-file settings.

A value supplied through ``<NAME>_FILE`` is authoritative: approved
secret-file injection cannot be silently overridden by a weaker plain
environment copy. The plain environment variable remains the fallback when
no secret file is configured, and an empty secret file falls through to it
rather than blanking a setting.
"""

from __future__ import annotations

import os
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
