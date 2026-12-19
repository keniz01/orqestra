"""Tenant-filtered embedding and retrieval contracts."""

from __future__ import annotations

import math
from collections.abc import Sequence
from hashlib import sha256
from typing import Protocol




class EmbeddingProvider(Protocol):
    def embed(self, text: str) -> Sequence[float]:
        ...


class HashEmbeddingProvider:
    """Deterministic local embedding suitable for a dependency-free index."""

    def __init__(self, dimensions: int = 32) -> None:
        if dimensions < 4:
            raise ValueError("dimensions must be at least 4")
        self._dimensions = dimensions

    def embed(self, text: str) -> tuple[float, ...]:
        tokens = text.lower().split()
        vector = [0.0] * self._dimensions
        for token in tokens:
            digest = sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self._dimensions
            vector[index] += 1.0 if digest[4] % 2 else -1.0
        magnitude = math.sqrt(sum(value * value for value in vector))
        return tuple(value / magnitude for value in vector) if magnitude else tuple(vector)
