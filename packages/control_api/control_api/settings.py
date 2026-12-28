"""Server-owned environment and secret-file settings.

A value supplied through ``<NAME>_FILE`` is authoritative: approved
secret-file injection cannot be silently overridden by a weaker plain
environment copy. The plain environment variable remains the fallback when
no secret file is configured, and an empty secret file falls through to it
rather than blanking a setting.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from temporalio.client import TLSConfig

from governance import GovernanceEventAppender, OpenMetadataSubmissionClient
from memory_service import (
    EmbeddingProvider,
    OllamaEmbeddingProvider,
    OpenAIEmbeddingProvider,
    PresidioRedactionProvider,
    TenantScopedRedactionBoundary,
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


def bounded_float_setting(
    name: str,
    *,
    default: str | None = None,
    minimum: float,
    maximum: float,
) -> float:
    """Read a finite float constrained to a server-owned interval."""
    value = required_setting(name, default=default)
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number.") from exc
    if not math.isfinite(parsed) or not minimum <= parsed <= maximum:
        raise ValueError(
            f"{name} must be finite and between {minimum} and {maximum}."
        )
    return parsed


def bounded_int_setting(
    name: str,
    *,
    default: str | None = None,
    minimum: int,
    maximum: int,
) -> int:
    """Read an integer constrained to a server-owned interval."""
    value = required_setting(name, default=default)
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer.") from exc
    if not minimum <= parsed <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}.")
    return parsed


def is_production_environment() -> bool:
    return read_setting("ORQESTRA_ENVIRONMENT").lower() in _PRODUCTION_ENVIRONMENTS


def load_json_object(raw: str, *, label: str) -> dict[str, object]:
    """Parse a server-owned JSON object, rejecting duplicate keys."""

    def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"{label} contains a duplicate key: {key}.")
            result[key] = value
        return result

    data = json.loads(raw, object_pairs_hook=_pairs)
    if not isinstance(data, dict):
        raise ValueError(f"{label} must be a JSON object.")
    return data


WORKFLOW_BACKENDS = frozenset({"shadow", "temporal"})

_DEFAULT_TEMPORAL_TASK_QUEUE = "orqestra-governed-read"


@dataclass(frozen=True)
class TemporalSettings:
    """Server-owned Temporal wiring (custom engine deleted in Wave 3-E)."""

    backend: str
    address: str
    namespace: str
    task_queue: str = _DEFAULT_TEMPORAL_TASK_QUEUE
    api_key: str | None = None
    tls: bool = False
    tls_ca: bytes | None = None
    tls_client_cert: bytes | None = None
    tls_client_key: bytes | None = None

    @property
    def enabled(self) -> bool:
        return self.backend in WORKFLOW_BACKENDS

    @property
    def tls_config(self) -> TLSConfig | bool | None:
        """Client TLS, including a client certificate for mutual TLS."""
        if not self.tls:
            return None
        if self.tls_client_cert is not None or self.tls_ca is not None:
            from temporalio.client import TLSConfig

            host = self.address.rsplit(":", 1)[0]
            return TLSConfig(
                server_root_ca_cert=self.tls_ca,
                domain=host or None,
                client_cert=self.tls_client_cert,
                client_private_key=self.tls_client_key,
            )
        return True


def temporal_settings_from_environment() -> TemporalSettings:
    """Construct Temporal settings, failing closed on unknown backends."""
    backend = required_setting(
        "ORQESTRA_WORKFLOW_BACKEND", default="temporal"
    ).lower()
    if backend not in WORKFLOW_BACKENDS:
        raise ValueError("ORQESTRA_WORKFLOW_BACKEND is not allowlisted.")
    tls_value = required_setting("ORQESTRA_TEMPORAL_TLS", default="false").lower()
    if tls_value not in {"true", "false", "1", "0"}:
        raise ValueError("ORQESTRA_TEMPORAL_TLS must be a boolean.")
    api_key = read_setting("ORQESTRA_TEMPORAL_API_KEY") or None
    tls = tls_value in {"true", "1"}
    tls_ca = _read_tls_file("ORQESTRA_TEMPORAL_TLS_CA_FILE", tls=tls)
    tls_client_cert = _read_tls_file(
        "ORQESTRA_TEMPORAL_TLS_CLIENT_CERT_FILE", tls=tls
    )
    tls_client_key = _read_tls_file(
        "ORQESTRA_TEMPORAL_TLS_CLIENT_KEY_FILE", tls=tls
    )
    if (tls_client_cert is None) != (tls_client_key is None):
        raise ValueError(
            "ORQESTRA_TEMPORAL_TLS_CLIENT_CERT_FILE and "
            "ORQESTRA_TEMPORAL_TLS_CLIENT_KEY_FILE must be set together."
        )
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
        tls_ca=tls_ca,
        tls_client_cert=tls_client_cert,
        tls_client_key=tls_client_key,
    )


def _read_tls_file(name: str, *, tls: bool) -> bytes | None:
    path = read_setting(name)
    if not path:
        return None
    if not tls:
        raise ValueError(f"{name} requires ORQESTRA_TEMPORAL_TLS.")
    try:
        value = Path(path).read_bytes()
    except OSError as exc:
        raise ValueError(f"{name} is not readable.") from exc
    if not value.strip():
        raise ValueError(f"{name} must not be empty.")
    return value


def governance_submission_client_from_environment(
    audit_sink: GovernanceEventAppender | None = None,
) -> OpenMetadataSubmissionClient | None:
    """Build the OpenMetadata submission client, or None when unconfigured.

    Catalog-to-OpenMetadata sync is opt-in via ``ORQESTRA_OPENMETADATA_ENDPOINT``;
    when configured, every submission is redacted by Presidio behind the
    tenant-scoped boundary before any bytes leave the process, and the API
    token (secret-file preferred) is sent as a bearer token.
    """
    endpoint = read_setting("ORQESTRA_OPENMETADATA_ENDPOINT")
    if not endpoint:
        return None
    redactor = TenantScopedRedactionBoundary(
        PresidioRedactionProvider(
            required_setting(
                "ORQESTRA_PRESIDIO_ANALYZER_ENDPOINT",
                default="http://presidio-analyzer:3000/analyze",
            ),
            required_setting(
                "ORQESTRA_PRESIDIO_ANONYMIZER_ENDPOINT",
                default="http://presidio-anonymizer:3000/anonymize",
            ),
            timeout_seconds=bounded_float_setting(
                "ORQESTRA_PRESIDIO_TIMEOUT",
                default="5",
                minimum=0.1,
                maximum=300,
            ),
        )
    )
    return OpenMetadataSubmissionClient(
        endpoint,
        redactor=redactor,
        audit_sink=audit_sink,
        api_token=read_setting("ORQESTRA_OPENMETADATA_API_TOKEN") or None,
        timeout_seconds=bounded_float_setting(
            "ORQESTRA_GOVERNANCE_TIMEOUT",
            default="5",
            minimum=0.1,
            maximum=300,
        ),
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
            timeout_seconds=bounded_float_setting(
                "ORQESTRA_EMBEDDING_TIMEOUT",
                default="30",
                minimum=0.1,
                maximum=300,
            ),
            max_input_chars=bounded_int_setting(
                "ORQESTRA_EMBEDDING_MAX_INPUT_CHARS",
                default="12000",
                minimum=1,
                maximum=1_000_000,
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
        timeout_seconds=bounded_float_setting(
            "ORQESTRA_EMBEDDING_TIMEOUT",
            default="10",
            minimum=0.1,
            maximum=300,
        ),
        max_input_chars=bounded_int_setting(
            "ORQESTRA_EMBEDDING_MAX_INPUT_CHARS",
            default="12000",
            minimum=1,
            maximum=1_000_000,
        ),
    )
