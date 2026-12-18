"""Compatibility re-export of the shared prompt guardrail.

The implementation lives in ``execution_kernel.guardrail`` so every model
boundary (planning, embeddings) shares one pattern set.
"""

from execution_kernel.guardrail import PromptGuardrail, PromptGuardrailViolation

__all__ = ["PromptGuardrail", "PromptGuardrailViolation"]
