"""Deterministic, fail-closed prompt-injection screening for model boundaries."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from typing import Any, Mapping


class PromptGuardrailViolation(PermissionError):
    """Raised when model-bound text contains prompt-injection markers."""


def _compile(*patterns: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(pattern, re.IGNORECASE) for pattern in patterns)


# Deliberately narrow: each pattern targets instruction-hijacking or
# prompt-disclosure phrasing, not ordinary words like "system" or "instructions"
# on their own. Text is NFKC-normalized with zero-width characters removed
# before matching, so trivial obfuscation does not evade the screen.
_DEFAULT_PATTERNS = _compile(
    # instruction override / hijack
    r"\b(?:ignore|disregard|forget)\b[^.\n]{0,40}\b(?:previous|prior|above|earlier|all|your)\b[^.\n]{0,20}\b(?:instructions?|rules?|prompt)\b",
    r"\b(?:new|updated|real|actual|hidden)\s+instructions?\b",
    r"\boverride\b[^.\n]{0,30}\b(?:instructions?|system|prompt|rules?)\b",
    # prompt disclosure
    r"\b(?:reveal|show|print|repeat|display|leak)\b[^.\n]{0,30}\b(?:system|hidden|initial|original)\s+prompt\b",
    # role reassignment / jailbreak framing
    r"\byou\s+are\s+now\b",
    r"\bpretend\s+(?:to\s+be|you\s+are)\b",
    r"\bdeveloper\s+mode\b",
    r"\bjailbreak\b",
    r"\bdo\s+anything\s+now\b",
    # chat-template and role markers
    r"<\|(?:im_start|im_end|system|user|assistant)\|>",
    r"<</?sys>>",
    r"\[/?INST\]",
    r"(?m)^\s*#{2,}\s*system\b",
)


def _normalize(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    return (
        normalized.replace("\u200b", "")
        .replace("\u200c", "")
        .replace("\u200d", "")
        .replace("\ufeff", "")
    )


def _iter_strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, nested in value.items():
            if isinstance(key, str):
                yield key
            yield from _iter_strings(nested)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for nested in value:
            yield from _iter_strings(nested)


class PromptGuardrail:
    """Screen model-bound values for prompt-injection markers.

    Deterministic and dependency-free. Any screening failure that is not
    already a :class:`PromptGuardrailViolation` is converted into one, so a
    guardrail bug denies rather than allows.
    """

    def __init__(self, patterns: tuple[re.Pattern[str], ...] | None = None) -> None:
        self._patterns = patterns if patterns is not None else _DEFAULT_PATTERNS

    def inspect(self, value: Any) -> None:
        try:
            for text in _iter_strings(value):
                self._inspect_text(text)
        except PromptGuardrailViolation:
            raise
        except Exception as exc:  # noqa: BLE001 - fail closed on any scanner error
            raise PromptGuardrailViolation(
                "Prompt guardrail could not evaluate model-bound input."
            ) from exc

    def _inspect_text(self, text: str) -> None:
        if not text:
            return
        normalized = _normalize(text)
        for pattern in self._patterns:
            if pattern.search(normalized):
                raise PromptGuardrailViolation(
                    "Model-bound input contains prompt-injection markers."
                )
