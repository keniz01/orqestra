"""Open Policy Agent policy-service integration."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any
from urllib import error, request

from .policy_service import PolicyDecisionRequest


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
                body = response.read()
        except (error.URLError, TimeoutError, OSError) as exc:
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
