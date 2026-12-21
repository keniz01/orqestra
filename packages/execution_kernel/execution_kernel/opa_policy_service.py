"""Open Policy Agent policy-service integration."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from datetime import datetime, timezone
from typing import Any
from urllib import error, request

from .contracts import CapabilityRequest
from .policy import DecisionProvenance, PolicyDecision, PolicyEvaluator
from .policy_service import PolicyDecisionRequest, PolicyDecisionResponse, PolicyService


class OpaPolicyService:
    """Call OPA's decision API and reject malformed responses."""

    def __init__(
        self,
        url: str,
        *,
        timeout_seconds: float = 1.0,
        opener: Callable[..., Any] = request.urlopen,
    ) -> None:
        normalized_url = url.strip().rstrip("/")
        if not normalized_url:
            raise ValueError("OPA URL must not be empty")
        if timeout_seconds <= 0:
            raise ValueError("OPA timeout must be positive")
        self._health_url = f"{normalized_url}/health"
        self._url = f"{normalized_url}/v1/data/gateway/evaluate"
        self._timeout_seconds = timeout_seconds
        self._opener = opener

    @classmethod
    def from_environment(cls) -> "OpaPolicyService":
        """Build the OPA client from server-owned environment settings."""

        url = os.getenv("ORQESTRA_OPA_URL", "").strip()
        if not url:
            raise RuntimeError("ORQESTRA_OPA_URL is required.")
        return cls(
            url,
            timeout_seconds=float(os.getenv("ORQESTRA_OPA_TIMEOUT", "1.0")),
        )

    def check_ready(self) -> bool:
        """Return false when the policy service cannot be reached."""

        health_request = request.Request(self._health_url, method="GET")
        try:
            with self._opener(health_request, timeout=self._timeout_seconds) as response:
                status = getattr(response, "status", None)
        except (error.URLError, TimeoutError, OSError):
            return False
        return isinstance(status, int) and 200 <= status < 300

    def decide(self, request_data: PolicyDecisionRequest) -> Mapping[str, object]:
        """Return the validated OPA result document."""

        input_document = {
            "principal": {
                "user_id": request_data.user_id,
                "org_id": request_data.tenant_id,
                "roles": sorted(request_data.roles),
            },
            "tenant_id": request_data.tenant_id,
            "capability": request_data.capability,
            "database_id": request_data.database_id,
            "connector_id": request_data.connector_id,
            "action": request_data.action,
            "tables": list(request_data.tables),
            "referenced_columns": sorted(request_data.columns),
            "purpose": request_data.purpose,
            "task_id": request_data.task_id,
        }
        request_id = hashlib.sha256(
            json.dumps(input_document, sort_keys=True).encode("utf-8")
        ).hexdigest()
        input_document["request_id"] = request_id
        payload = json.dumps({"input": input_document}).encode("utf-8")
        http_request = request.Request(
            self._url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener(http_request, timeout=self._timeout_seconds) as response:
                status = getattr(response, "status", None)
                if not isinstance(status, int) or not 200 <= status < 300:
                    raise ConnectionError("OPA returned a non-success status.")
                body = response.read()
        except (ConnectionError, error.URLError, TimeoutError, OSError) as exc:
            raise ConnectionError("OPA request failed.") from exc

        try:
            document = json.loads(body)
            result = document["result"]
        except (TypeError, ValueError, KeyError) as exc:
            raise ValueError("OPA response was malformed.") from exc
        if not isinstance(result, Mapping):
            raise ValueError("OPA result must be an object.")

        allowed = result.get("allowed")
        reason = result.get("reason")
        policy_version = result.get("policy_version")
        decision_id = result.get("decision_id")
        masked_columns = result.get("masked_columns", [])
        if type(allowed) is not bool:
            raise ValueError("OPA allowed must be a boolean.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("OPA reason must be a non-empty string.")
        if not isinstance(policy_version, str) or not policy_version.strip():
            raise ValueError("OPA policy_version must be a non-empty string.")
        if not isinstance(decision_id, str) or not decision_id.strip():
            raise ValueError("OPA decision_id must be a non-empty string.")
        if (
            isinstance(masked_columns, (str, bytes))
            or not isinstance(masked_columns, (list, tuple, set, frozenset))
            or not all(isinstance(column, str) and column.strip() for column in masked_columns)
        ):
            raise ValueError("OPA masked_columns must be a collection of strings.")
        return {
            "allowed": allowed,
            "reason": reason.strip(),
            "masked_columns": tuple(column.strip().lower() for column in masked_columns),
            "provenance": {
                "source": "opa",
                "policy_version": policy_version.strip(),
                "decision_id": decision_id.strip(),
                "evaluated_at": datetime.now(timezone.utc),
                "tenant_id": request_data.tenant_id,
            },
        }


class OpaPolicyEvaluator(PolicyEvaluator):
    """Translate the OPA decision boundary into a fail-closed kernel evaluator."""

    def __init__(
        self,
        service: PolicyService,
        *,
        timeout_seconds: float = 1.0,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        decision_recorder: Callable[[bool], None] | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._service = service
        self._timeout_seconds = timeout_seconds
        self._clock = clock
        self._decision_recorder = decision_recorder

    def evaluate(self, request: CapabilityRequest) -> PolicyDecision:
        decision = self._evaluate(request)
        if self._decision_recorder is not None:
            self._decision_recorder(decision.allowed)
        return decision

    def _evaluate(self, request: CapabilityRequest) -> PolicyDecision:
        decision_request = PolicyDecisionRequest.from_capability_request(request)
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            future = executor.submit(self._service.decide, decision_request)
            raw_response = future.result(timeout=self._timeout_seconds)
        except (FutureTimeoutError, TimeoutError):
            executor.shutdown(wait=False, cancel_futures=True)
            return self._failure(decision_request, "OPA unavailable: timeout.")
        except (ConnectionError, OSError):
            executor.shutdown(wait=False, cancel_futures=True)
            return self._failure(decision_request, "OPA unavailable.")
        except Exception:
            executor.shutdown(wait=False, cancel_futures=True)
            return self._failure(decision_request, "OPA unavailable.")
        else:
            executor.shutdown(wait=True)

        response = self._parse_response(raw_response)
        if response is None:
            return self._failure(decision_request, "OPA response was malformed.")
        if response.provenance.tenant_id != decision_request.tenant_id:
            return self._failure(decision_request, "OPA tenant mismatch.")
        return PolicyDecision(
            allowed=response.allowed,
            reason=response.reason,
            masked_columns=response.masked_columns,
            provenance=response.provenance,
        )

    def _parse_response(self, raw_response: object) -> PolicyDecisionResponse | None:
        if isinstance(raw_response, PolicyDecisionResponse):
            return raw_response
        if not isinstance(raw_response, Mapping):
            return None
        try:
            provenance_value = raw_response["provenance"]
            if isinstance(provenance_value, DecisionProvenance):
                provenance = provenance_value
            elif isinstance(provenance_value, Mapping):
                provenance = DecisionProvenance(
                    source=provenance_value["source"],
                    policy_version=provenance_value["policy_version"],
                    decision_id=provenance_value["decision_id"],
                    evaluated_at=provenance_value["evaluated_at"],
                    tenant_id=provenance_value["tenant_id"],
                )
            else:
                return None
            return PolicyDecisionResponse(
                allowed=raw_response["allowed"],
                reason=raw_response["reason"],
                masked_columns=raw_response.get("masked_columns", ()),
                provenance=provenance,
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            return None

    def _failure(self, request: PolicyDecisionRequest, reason: str) -> PolicyDecision:
        decision_id = hashlib.sha256(
            f"{request.tenant_id}:{request.user_id}:{request.capability}:"
            f"{request.database_id}".encode("utf-8")
        ).hexdigest()
        return PolicyDecision(
            allowed=False,
            reason=reason,
            provenance=DecisionProvenance(
                source="opa",
                policy_version="unavailable",
                decision_id=decision_id,
                evaluated_at=self._clock(),
                tenant_id=request.tenant_id,
            ),
        )
