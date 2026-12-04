from __future__ import annotations

import io
import json
from unittest.mock import patch

import pytest

from memory_service import OpenAIEmbeddingProvider


class _Response:
    def __init__(self, payload: object) -> None:
        self._body = io.BytesIO(json.dumps(payload).encode("utf-8"))

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self, *args, **kwargs):
        return self._body.read(*args, **kwargs)


def test_openai_provider_sends_fixed_model_contract_and_validates_vector():
    payload = {"data": [{"embedding": [0.25] * 1536}]}
    with patch(
        "urllib.request.urlopen",
        return_value=_Response(payload),
    ) as urlopen:
        vector = OpenAIEmbeddingProvider("test-key").embed("catalog text")

    request = urlopen.call_args.args[0]
    assert json.loads(request.data) == {
        "input": "catalog text",
        "model": "text-embedding-3-small",
        "dimensions": 1536,
    }
    assert request.headers["Authorization"] == "Bearer test-key"
    assert len(vector) == 1536


def test_openai_provider_rejects_invalid_vector_response():
    with patch(
        "urllib.request.urlopen",
        return_value=_Response({"data": [{"embedding": [0.0]}]}),
    ):
        with pytest.raises(RuntimeError, match="invalid response"):
            OpenAIEmbeddingProvider("test-key").embed("catalog text")
