"""Fail-closed, tenant-scoped boundary for external PII redaction providers."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from execution_kernel import Principal


class RedactionProvider(Protocol):
    """Adapter contract for a configured redaction service such as Presidio."""

    def redact(self, *, org_id: str, text: str) -> str:
        """Return redacted text for the supplied tenant; never return raw on error."""
        ...


class RedactionUnavailableError(RuntimeError):
    """Raised without exposing provider errors or potentially sensitive input."""


class RedactionProviderError(RuntimeError):
    """Raised by a provider adapter when its service cannot redact input."""


class PresidioRedactionProvider:
    """HTTP adapter for the separately deployed Presidio analyzer/anonymizer."""

    def __init__(
        self,
        analyzer_endpoint: str,
        anonymizer_endpoint: str,
        *,
        timeout_seconds: float = 5.0,
        max_input_chars: int = 12_000,
        entities: Sequence[str] = (
            "EMAIL_ADDRESS",
            "PHONE_NUMBER",
            "PERSON",
            "CREDIT_CARD",
            "US_SSN",
        ),
    ) -> None:
        if not analyzer_endpoint or not anonymizer_endpoint:
            raise ValueError("Presidio endpoints must be configured")
        if timeout_seconds <= 0 or max_input_chars < 1:
            raise ValueError("Presidio limits must be positive")
        if not entities or any(not isinstance(item, str) or not item for item in entities):
            raise ValueError("Presidio entities must be non-empty strings")
        self._analyzer_endpoint = analyzer_endpoint
        self._anonymizer_endpoint = anonymizer_endpoint
        self._timeout_seconds = timeout_seconds
        self._max_input_chars = max_input_chars
        self._entities = tuple(entities)

    def redact(self, *, org_id: str, text: str) -> str:
        del org_id
        if len(text) > self._max_input_chars:
            raise ValueError("text exceeds the configured redaction limit")
        analysis = self._request(
            self._analyzer_endpoint,
            {
                "text": text,
                "language": "en",
                "entities": list(self._entities),
            },
        )
        if not isinstance(analysis, list):
            raise RedactionProviderError("Presidio analysis response is malformed.")
        anonymized = self._request(
            self._anonymizer_endpoint,
            {
                "text": text,
                "analyzer_results": analysis,
                "anonymizers": {
                    "DEFAULT": {
                        "type": "replace",
                        "params": {"new_value": "[REDACTED]"},
                    }
                },
            },
        )
        if not isinstance(anonymized, Mapping) or not isinstance(
            anonymized.get("text"), str
        ):
            raise RedactionProviderError("Presidio anonymization response is malformed.")
        return anonymized["text"]

    def _request(self, endpoint: str, payload: Mapping[str, object]) -> object:
        request = Request(
            endpoint,
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers={"content-type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self._timeout_seconds) as response:
                body = response.read()
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise RedactionProviderError("Presidio service is unavailable.") from exc
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RedactionProviderError("Presidio response is malformed.") from exc


class TenantScopedRedactionBoundary:
    """Validate tenant ownership and normalize provider failures for callers."""

    def __init__(self, provider: RedactionProvider) -> None:
        self._provider = provider

    def redact(self, principal: Principal, *, org_id: str, text: str) -> str:
        if not isinstance(org_id, str) or not org_id.strip():
            raise ValueError("org_id must be a non-empty string")
        if principal.org_id != org_id.strip():
            raise PermissionError("Redaction is not authorized for this tenant.")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be a non-empty string")
        try:
            result = self._provider.redact(org_id=org_id.strip(), text=text)
        except RedactionProviderError as exc:
            raise RedactionUnavailableError("Redaction provider is unavailable.") from exc
        if not isinstance(result, str) or not result.strip():
            raise RedactionUnavailableError("Redaction provider returned no usable result.")
        return result
