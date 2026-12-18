"""Typed planning for governed read workflows."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from threading import Lock
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlsplit

from execution_kernel import Principal

from .context import GovernedContext, estimate_tokens
from .contracts import (
    PlanProvenance,
    ReadPlanStep,
    ReadWorkflowPlan,
    WorkflowBudget,
)
from .guardrail import PromptGuardrail

MAX_GOAL_LENGTH = 4_096
MAX_PROVIDER_RESPONSE_BYTES = 1_000_000


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded exponential retry policy for plan generation calls."""

    max_attempts: int = 3
    initial_delay_seconds: float = 0.0
    backoff_multiplier: float = 2.0
    max_delay_seconds: float = 300.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least one")
        if self.initial_delay_seconds < 0:
            raise ValueError("initial_delay_seconds must not be negative")
        if self.backoff_multiplier < 1:
            raise ValueError("backoff_multiplier must be at least one")
        if self.max_delay_seconds < self.initial_delay_seconds:
            raise ValueError(
                "max_delay_seconds must not be less than initial_delay_seconds"
            )

    def can_retry(self, attempts: int) -> bool:
        if attempts < 0:
            raise ValueError("attempts must not be negative")
        return attempts < self.max_attempts

    def delay_for(self, attempts: int) -> float:
        if attempts < 0:
            raise ValueError("attempts must not be negative")
        delay = self.initial_delay_seconds * (self.backoff_multiplier**attempts)
        return min(delay, self.max_delay_seconds)


@dataclass(frozen=True, slots=True)
class PlannedGoal:
    """A trusted principal's goal paired with bounded governed context."""

    principal: Principal
    goal: str
    context: GovernedContext


class TypedPlanGenerator(Protocol):
    """A model boundary that can return typed plans but never raw SQL."""

    def generate(
        self, principal: Principal, goal: str, context: GovernedContext
    ) -> ReadWorkflowPlan:
        ...


class ModelProviderError(RuntimeError):
    """Base error for failures at the external model boundary."""


class ModelProviderUnavailableError(ModelProviderError):
    """Raised when the provider cannot produce a response."""


class ModelProviderResponseError(ModelProviderError):
    """Raised when the provider returns an invalid response."""


class ModelProviderCircuitOpenError(ModelProviderUnavailableError):
    """Raised while the provider circuit breaker is open."""


class HttpTransport(Protocol):
    """Small injectable HTTP boundary for deterministic provider tests."""

    def send(
        self,
        endpoint: str,
        headers: Mapping[str, str],
        body: bytes,
        timeout: float,
    ) -> tuple[int, bytes]:
        ...


def _urlopen_transport(
    endpoint: str,
    headers: Mapping[str, str],
    body: bytes,
    timeout: float,
) -> tuple[int, bytes]:
    request = Request(endpoint, data=body, headers=dict(headers), method="POST")
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except HTTPError as exc:
        return exc.code, exc.read()
    except (OSError, URLError, TimeoutError) as exc:
        raise ModelProviderUnavailableError(
            "Model provider request failed."
        ) from exc


class HttpTypedPlanGenerator:
    """Generate a typed plan through a bounded, redacted HTTP provider call."""

    def __init__(
        self,
        *,
        endpoint: str,
        model: str,
        allowed_capabilities: frozenset[str],
        prompt_version: str,
        api_key: str | None = None,
        timeout_seconds: float = 10.0,
        retry_policy: RetryPolicy = RetryPolicy(max_attempts=3),
        circuit_failure_threshold: int = 3,
        circuit_recovery_seconds: float = 30.0,
        max_steps: int = 32,
        max_evidence: int = 128,
        transport: HttpTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        guardrail: PromptGuardrail | None = None,
        max_prompt_tokens: int = 8_192,
    ) -> None:
        parsed_endpoint = urlsplit(endpoint)
        if (
            parsed_endpoint.scheme not in {"http", "https"}
            or not parsed_endpoint.netloc
            or parsed_endpoint.username is not None
            or parsed_endpoint.password is not None
            or parsed_endpoint.query
            or parsed_endpoint.fragment
        ):
            raise ValueError("endpoint must use http or https")
        if not model.strip() or not prompt_version.strip():
            raise ValueError("model and prompt_version are required")
        if not allowed_capabilities:
            raise ValueError("allowed_capabilities must not be empty")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if circuit_failure_threshold < 1:
            raise ValueError("circuit_failure_threshold must be positive")
        if circuit_recovery_seconds <= 0:
            raise ValueError("circuit_recovery_seconds must be positive")
        if max_steps < 1 or max_evidence < 1:
            raise ValueError("plan budgets must be positive")
        if max_prompt_tokens < 1:
            raise ValueError("max_prompt_tokens must be positive")
        self._endpoint = endpoint
        self._model = model.strip()
        self._allowed_capabilities = frozenset(allowed_capabilities)
        self._prompt_version = prompt_version.strip()
        self._api_key = api_key.strip() if api_key and api_key.strip() else None
        self._timeout_seconds = timeout_seconds
        self._retry_policy = retry_policy
        self._circuit_failure_threshold = circuit_failure_threshold
        self._circuit_recovery_seconds = circuit_recovery_seconds
        self._max_steps = max_steps
        self._max_evidence = max_evidence
        self._transport = transport or _FunctionHttpTransport(_urlopen_transport)
        self._sleep = sleep
        self._monotonic = monotonic
        self._guardrail = guardrail if guardrail is not None else PromptGuardrail()
        self._max_prompt_tokens = max_prompt_tokens
        self._lock = Lock()
        self._consecutive_failures = 0
        self._opened_at: float | None = None

    def generate(
        self, principal: Principal, goal: str, context: GovernedContext
    ) -> ReadWorkflowPlan:
        if context.tenant_id != principal.org_id:
            raise PermissionError("planning context crossed the tenant boundary")
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("goal must be a non-empty string")
        if len(goal.strip()) > MAX_GOAL_LENGTH:
            raise ValueError("goal exceeds the maximum length")
        self._ensure_circuit_available()
        payload = {
            "model": self._model,
            "prompt_version": self._prompt_version,
            "goal": goal.strip(),
            "tenant_scope": "tenant-scoped",
            "allowed_capabilities": sorted(self._allowed_capabilities),
            "budget": {
                "max_steps": self._max_steps,
                "max_evidence": self._max_evidence,
            },
            "context": _provider_context(context),
        }
        self._guardrail.inspect(payload)
        serialized = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        if estimate_tokens(serialized) > self._max_prompt_tokens:
            raise ValueError("planning request exceeds the token budget")
        body = serialized.encode()
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            response_body = self._request(headers, body)
            if len(response_body) > MAX_PROVIDER_RESPONSE_BYTES:
                raise ModelProviderResponseError(
                    "Model provider response exceeds the maximum size."
                )
            plan = _parse_provider_plan(
                response_body,
                requested_goal=goal.strip(),
                max_steps=self._max_steps,
                max_evidence=self._max_evidence,
                guardrail=self._guardrail,
            )
        except ModelProviderError:
            self._record_failure()
            raise
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            self._record_failure()
            raise ModelProviderResponseError(
                "Model provider returned an invalid plan."
            ) from exc
        self._record_success()
        return plan

    def _request(self, headers: Mapping[str, str], body: bytes) -> bytes:
        last_error: Exception | None = None
        for attempt in range(self._retry_policy.max_attempts):
            try:
                status, response_body = self._transport.send(
                    self._endpoint,
                    headers,
                    body,
                    self._timeout_seconds,
                )
            except (ModelProviderUnavailableError, OSError, TimeoutError) as exc:
                if not isinstance(exc, ModelProviderUnavailableError):
                    exc = ModelProviderUnavailableError(
                        "Model provider request failed."
                    )
                last_error = exc
            else:
                if 200 <= status < 300:
                    return response_body
                if status not in (408, 429) and not 500 <= status < 600:
                    raise ModelProviderResponseError(
                        "Model provider rejected the planning request."
                    )
                last_error = ModelProviderUnavailableError(
                    "Model provider is temporarily unavailable."
                )
            if not self._retry_policy.can_retry(attempt + 1):
                break
            self._sleep(self._retry_policy.delay_for(attempt))
        raise ModelProviderUnavailableError(
            "Model provider did not return a plan."
        ) from last_error

    def _ensure_circuit_available(self) -> None:
        with self._lock:
            if self._opened_at is None:
                return
            if self._monotonic() - self._opened_at >= self._circuit_recovery_seconds:
                self._opened_at = None
                self._consecutive_failures = 0
                return
        raise ModelProviderCircuitOpenError("Model provider circuit is open.")

    def _record_failure(self) -> None:
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._circuit_failure_threshold:
                self._opened_at = self._monotonic()

    def _record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._opened_at = None


class _FunctionHttpTransport:
    def __init__(self, function: Callable[..., tuple[int, bytes]]) -> None:
        self._function = function

    def send(
        self,
        endpoint: str,
        headers: Mapping[str, str],
        body: bytes,
        timeout: float,
    ) -> tuple[int, bytes]:
        return self._function(endpoint, headers, body, timeout)


def _provider_context(context: GovernedContext) -> dict[str, object]:
    return {
        "catalog": [
            {
                "source_id": source.source_id,
                "kind": source.kind.value,
                "classification": source.classification.name.lower(),
                "tables": [
                    {
                        "table_id": table.table_id,
                        "name": table.name,
                        "classification": table.classification.name.lower(),
                        "columns": [
                            {
                                "column_id": column.name,
                                "data_type": column.data_type,
                                "classification": column.classification.name.lower(),
                            }
                            for column in table.columns
                        ],
                    }
                    for table in source.tables
                ],
            }
            for source in context.catalog
        ],
        "memories": [
            {
                "source_id": memory.provenance.source_id,
                "classification": memory.classification.value,
            }
            for memory in context.memories
        ],
    }


def _parse_provider_plan(
    response_body: bytes,
    *,
    requested_goal: str,
    max_steps: int,
    max_evidence: int,
    guardrail: PromptGuardrail | None = None,
) -> ReadWorkflowPlan:
    active_guardrail = guardrail if guardrail is not None else PromptGuardrail()
    decoded = json.loads(response_body)
    if isinstance(decoded, Mapping) and "plan" in decoded:
        decoded = decoded["plan"]
    if not isinstance(decoded, Mapping):
        raise ModelProviderResponseError("Model provider response must be an object.")
    if set(decoded) - {"goal", "steps", "budget"}:
        raise ModelProviderResponseError("Model provider response has unknown fields.")
    if decoded.get("goal") != requested_goal:
        raise ModelProviderResponseError("Model provider plan goal does not match.")
    raw_steps = decoded.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ModelProviderResponseError("Model provider plan steps are invalid.")
    if len(raw_steps) > max_steps:
        raise ModelProviderResponseError("Model provider plan exceeds the step budget.")
    steps: list[ReadPlanStep] = []
    for raw_step in raw_steps:
        if not isinstance(raw_step, Mapping):
            raise ModelProviderResponseError("Model provider plan step is invalid.")
        if set(raw_step) - {"step_id", "capability", "arguments"}:
            raise ModelProviderResponseError("Model provider step has unknown fields.")
        active_guardrail.inspect(raw_step)
        arguments = raw_step.get("arguments", {})
        if not isinstance(arguments, Mapping):
            raise ModelProviderResponseError("Model provider step arguments are invalid.")
        step_id = raw_step.get("step_id")
        capability = raw_step.get("capability")
        if not isinstance(step_id, str) or not isinstance(capability, str):
            raise ModelProviderResponseError("Model provider step identity is invalid.")
        steps.append(
            ReadPlanStep(
                step_id,
                capability,
                arguments,
            )
        )
    raw_budget = decoded.get("budget", {})
    if not isinstance(raw_budget, Mapping):
        raise ModelProviderResponseError("Model provider budget is invalid.")
    if set(raw_budget) - {"max_steps", "max_evidence"}:
        raise ModelProviderResponseError("Model provider budget has unknown fields.")
    budget = WorkflowBudget(
        max_steps=raw_budget.get("max_steps", max_steps),
        max_evidence=raw_budget.get("max_evidence", max_evidence),
    )
    if budget.max_steps > max_steps or budget.max_evidence > max_evidence:
        raise ModelProviderResponseError("Model provider budget exceeds the limit.")
    return ReadWorkflowPlan(
        goal=requested_goal,
        steps=tuple(steps),
        budget=budget,
    )


class AllowlistedPlanProvider:
    """Select one configured plan generator and reject unapproved capabilities."""

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        prompt_version: str,
        generators: dict[str, TypedPlanGenerator],
        allowed_capabilities: frozenset[str],
    ) -> None:
        if not provider.strip() or not model.strip() or not prompt_version.strip():
            raise ValueError("provider, model, and prompt_version are required")
        if not allowed_capabilities:
            raise ValueError("allowed_capabilities must not be empty")
        self._provider = provider
        self._model = model
        self._prompt_version = prompt_version
        self._generators = dict(generators)
        self._allowed_capabilities = frozenset(allowed_capabilities)

    def plan(
        self, principal: Principal, goal: str, context: GovernedContext
    ) -> ReadWorkflowPlan:
        generator = self._generators.get(self._model)
        if generator is None:
            raise PermissionError("Configured model is not allowlisted.")
        plan = generator.generate(principal, goal, context)
        if not isinstance(plan, ReadWorkflowPlan):
            raise TypeError("Model provider must return a typed workflow plan.")
        if any(
            step.capability not in self._allowed_capabilities for step in plan.steps
        ):
            raise PermissionError("Model plan requested a capability outside the allowlist.")
        references = _context_references(context)
        return ReadWorkflowPlan(
            goal=plan.goal,
            steps=plan.steps,
            budget=plan.budget,
            provenance=PlanProvenance(
                provider=self._provider,
                model=self._model,
                prompt_version=self._prompt_version,
                context_references=references,
            ),
        )


class ReferenceTypedPlanGenerator:
    """Credential-free typed generator used when no external model is configured."""

    def generate(
        self, principal: Principal, goal: str, context: GovernedContext
    ) -> ReadWorkflowPlan:
        return DeterministicReadWorkflowPlanner().plan_for(
            principal,
            goal,
            context,
        )


class ModelReadWorkflowPlanner:
    """Validate model output before it reaches the governed orchestrator."""

    def __init__(self, provider: AllowlistedPlanProvider) -> None:
        self._provider = provider

    def plan_for(
        self,
        principal: Principal,
        goal: str,
        context: GovernedContext,
        *,
        budget: WorkflowBudget | None = None,
    ) -> ReadWorkflowPlan:
        if context.tenant_id != principal.org_id:
            raise PermissionError("planning context crossed the tenant boundary")
        plan = self._provider.plan(principal, goal, context)
        if plan.goal != goal.strip():
            raise ValueError("Model plan goal does not match the requested goal.")
        if budget is not None and len(plan.steps) > budget.max_steps:
            raise ValueError("Model plan exceeds the requested workflow budget.")
        return plan if budget is None else ReadWorkflowPlan(
            goal=plan.goal,
            steps=plan.steps,
            budget=budget,
            provenance=plan.provenance,
        )


class DeterministicReadWorkflowPlanner:
    """Turn a goal into typed intent without producing SQL or credentials."""

    def plan(self, goal: str) -> ReadWorkflowPlan:
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("goal must be a non-empty string")
        return ReadWorkflowPlan(
            goal=goal,
            steps=(
                ReadPlanStep(
                    "discover",
                    "catalog.search_semantic_metadata",
                    {"goal": goal.strip()},
                ),
            ),
        )

    def plan_for(
        self,
        principal: Principal,
        goal: str,
        context: GovernedContext,
        *,
        budget: WorkflowBudget | None = None,
    ) -> ReadWorkflowPlan:
        if context.tenant_id != principal.org_id:
            raise PermissionError("planning context crossed the tenant boundary")
        planned = self.plan(goal)
        steps = list(planned.steps)
        if context.catalog:
            steps.append(
                ReadPlanStep(
                    "read",
                    "data.plan_read_query",
                    {
                        "goal": planned.goal,
                        "source_ids": tuple(
                            source.source_id for source in context.catalog
                        ),
                    },
                )
            )
        return ReadWorkflowPlan(
            goal=planned.goal,
            steps=tuple(steps),
            budget=budget or planned.budget,
        )


def _context_references(context: GovernedContext) -> tuple[str, ...]:
    catalog = tuple(f"catalog:{source.source_id}" for source in context.catalog)
    memories = tuple(
        f"memory:{memory.provenance.source_id}"
        for memory in context.memories
    )
    return tuple(dict.fromkeys((*catalog, *memories)))
