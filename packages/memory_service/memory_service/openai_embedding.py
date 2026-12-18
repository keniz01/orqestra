"""OpenAI-compatible embedding providers with a fixed pgvector contract."""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from collections.abc import Sequence

from execution_kernel import PromptGuardrail


class OpenAICompatibleEmbeddingProvider:
    """Call an OpenAI-compatible embeddings endpoint."""
    def __init__(
        self,
        api_key: str | None,
        *,
        endpoint: str,
        model: str,
        dimensions: int = 1536,
        timeout_seconds: float = 10,
        max_input_chars: int = 12000,
        guardrail: PromptGuardrail | None = None,
    ) -> None:
        if api_key is not None and not api_key.strip():
            raise ValueError("api_key must be non-empty when provided")
        if not endpoint.strip():
            raise ValueError("endpoint must be a non-empty string")
        if not model.strip():
            raise ValueError("model must be a non-empty string")
        if dimensions != 1536:
            raise ValueError("embedding dimensions must be exactly 1536")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_input_chars < 1:
            raise ValueError("max_input_chars must be positive")
        self._api_key = api_key
        self._endpoint = endpoint
        self.model = model.strip()
        self.dimensions = dimensions
        self._timeout_seconds = timeout_seconds
        self._max_input_chars = max_input_chars
        self._guardrail = guardrail if guardrail is not None else PromptGuardrail()

    def embed(self, text: str) -> Sequence[float]:
        if not text.strip():
            raise ValueError("text must not be empty")
        if len(text) > self._max_input_chars:
            raise ValueError("text exceeds the embedding input limit")
        self._guardrail.inspect(text)
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request = urllib.request.Request(
            self._endpoint,
            data=json.dumps(
                {
                    "input": text,
                    "model": self.model,
                    "dimensions": self.dimensions,
                }
            ).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
                payload = json.load(response)
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise RuntimeError("Embedding provider request failed.") from exc
        try:
            vector = payload["data"][0]["embedding"]
            if len(vector) != self.dimensions:
                raise ValueError("embedding dimensions do not match the storage contract")
            values = tuple(float(value) for value in vector)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise RuntimeError("Embedding provider returned an invalid response.") from exc
        if not all(math.isfinite(value) for value in values):
            raise RuntimeError("Embedding provider returned non-finite values.")
        return values


class OpenAIEmbeddingProvider(OpenAICompatibleEmbeddingProvider):
    """Generate text-embedding-3-small vectors through OpenAI."""

    def __init__(
        self,
        api_key: str,
        *,
        endpoint: str = "https://api.openai.com/v1/embeddings",
        timeout_seconds: float = 10,
        max_input_chars: int = 12000,
    ) -> None:
        super().__init__(
            api_key,
            endpoint=endpoint,
            model="text-embedding-3-small",
            dimensions=1536,
            timeout_seconds=timeout_seconds,
            max_input_chars=max_input_chars,
        )


class OllamaEmbeddingProvider(OpenAICompatibleEmbeddingProvider):
    """Generate 1536-dimensional vectors through local Ollama."""

    def __init__(
        self,
        *,
        endpoint: str = "http://localhost:11434/v1/embeddings",
        model: str = "qwen3-embedding:4b",
        timeout_seconds: float = 30,
        max_input_chars: int = 12000,
    ) -> None:
        super().__init__(
            None,
            endpoint=endpoint,
            model=model,
            dimensions=1536,
            timeout_seconds=timeout_seconds,
            max_input_chars=max_input_chars,
        )
