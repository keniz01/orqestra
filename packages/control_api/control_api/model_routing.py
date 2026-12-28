"""Server-owned model/provider routing configuration.

Routes are keyed by tenant and task kind and are read only from server-owned
settings. Client input, goals, and model output never choose a route.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping

from read_workflows import (
    DEFAULT_TASK_KIND,
    HttpTypedPlanGenerator,
    ModelRoute,
    ReferenceTypedPlanGenerator,
    RoutedPlanProvider,
    TypedPlanGenerator,
)

from .settings import (
    bounded_float_setting,
    load_json_object,
    read_setting,
    required_setting,
)

PLANNING_ALLOWED_CAPABILITIES = frozenset(
    {"catalog.search_semantic_metadata", "data.plan_read_query"}
)
_TASK_KINDS = frozenset({DEFAULT_TASK_KIND})
_PROVIDERS = frozenset({"reference", "http"})
_ROUTE_FIELDS = frozenset(
    {
        "org_id",
        "task_kind",
        "provider",
        "model",
        "prompt_version",
        "endpoint",
        "api_key_setting",
        "timeout_seconds",
    }
)
_SETTING_NAME = re.compile(r"[A-Z][A-Z0-9_]*")


def model_plan_provider_from_environment(
    org_ids: Iterable[str],
    *,
    observer: Callable[[str], None] | None = None,
) -> RoutedPlanProvider:
    """Build the routed plan provider and require coverage for every tenant."""

    raw = read_setting("ORQESTRA_MODEL_ROUTES")
    if not raw:
        provider = RoutedPlanProvider((_legacy_route(observer),))
    else:
        data = load_json_object(raw, label="Model route configuration")
        unknown = set(data) - {"routes"}
        if unknown:
            raise ValueError("Model route configuration has unknown fields.")
        entries = data.get("routes")
        if not isinstance(entries, list) or not entries:
            raise ValueError(
                "Model route configuration requires a non-empty routes list."
            )
        provider = RoutedPlanProvider(
            [_route(entry, observer) for entry in entries]
        )
    provider.assert_covers(tuple(org_ids))
    return provider


def _legacy_route(observer: Callable[[str], None] | None) -> ModelRoute:
    return _build_route(
        org_id=None,
        task_kind=DEFAULT_TASK_KIND,
        provider=required_setting("ORQESTRA_MODEL_PROVIDER", default="reference"),
        model=required_setting("ORQESTRA_MODEL", default="reference-v1"),
        prompt_version=required_setting(
            "ORQESTRA_PROMPT_VERSION", default="goal-context-v1"
        ),
        endpoint=read_setting("ORQESTRA_MODEL_ENDPOINT"),
        api_key_setting="ORQESTRA_MODEL_API_KEY",
        timeout_seconds=bounded_float_setting(
            "ORQESTRA_MODEL_TIMEOUT",
            default="10",
            minimum=0.1,
            maximum=300,
        ),
        observer=observer,
    )


def _route(
    entry: object, observer: Callable[[str], None] | None
) -> ModelRoute:
    if not isinstance(entry, Mapping):
        raise ValueError("Each model route must be a JSON object.")
    unknown = set(entry) - _ROUTE_FIELDS
    if unknown:
        raise ValueError("Model route has unknown fields.")
    provider = _required_route_text(entry.get("provider"), "provider")
    model = _required_route_text(entry.get("model"), "model")
    org_id = entry.get("org_id")
    if org_id is not None and (
        not isinstance(org_id, str) or not org_id.strip()
    ):
        raise ValueError("Model route org_id must be a non-empty string.")
    task_kind = entry.get("task_kind", DEFAULT_TASK_KIND)
    if task_kind not in _TASK_KINDS:
        raise ValueError("Model route task_kind is not allowlisted.")
    prompt_version = entry.get("prompt_version")
    if prompt_version is None:
        prompt_version = required_setting(
            "ORQESTRA_PROMPT_VERSION", default="goal-context-v1"
        )
    elif not isinstance(prompt_version, str) or not prompt_version.strip():
        raise ValueError("Model route prompt_version must be a non-empty string.")
    return _build_route(
        org_id=org_id.strip() if isinstance(org_id, str) else None,
        task_kind=task_kind,
        provider=provider,
        model=model,
        prompt_version=prompt_version,
        endpoint=entry.get("endpoint"),
        api_key_setting=entry.get("api_key_setting", "ORQESTRA_MODEL_API_KEY"),
        timeout_seconds=entry.get(
            "timeout_seconds",
            bounded_float_setting(
                "ORQESTRA_MODEL_TIMEOUT",
                default="10",
                minimum=0.1,
                maximum=300,
            ),
        ),
        observer=observer,
    )


def _build_route(
    *,
    org_id: str | None,
    task_kind: str,
    provider: str,
    model: str,
    prompt_version: str,
    endpoint: object,
    api_key_setting: object,
    timeout_seconds: object,
    observer: Callable[[str], None] | None,
) -> ModelRoute:
    if provider not in _PROVIDERS:
        raise ValueError("ORQESTRA model provider is not allowlisted.")
    if endpoint is not None:
        if not isinstance(endpoint, str):
            raise ValueError("Model route endpoint must be a non-empty string.")
        endpoint = endpoint.strip() or None
    if not isinstance(api_key_setting, str) or not _SETTING_NAME.fullmatch(
        api_key_setting
    ):
        raise ValueError(
            "Model route api_key_setting must be an uppercase setting name."
        )
    if isinstance(timeout_seconds, bool) or not isinstance(
        timeout_seconds, (int, float, str)
    ):
        raise ValueError("Model route timeout_seconds must be a number.")
    try:
        timeout = float(timeout_seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError("Model route timeout_seconds must be a number.") from exc
    if not math.isfinite(timeout) or not 0.1 <= timeout <= 300:
        raise ValueError(
            "Model route timeout_seconds must be finite and between 0.1 and 300."
        )
    generator: TypedPlanGenerator
    if provider == "reference":
        if endpoint:
            raise ValueError("A reference model route must not define an endpoint.")
        generator = ReferenceTypedPlanGenerator()
    else:
        if not endpoint:
            raise ValueError("An http model route requires an endpoint.")
        generator = HttpTypedPlanGenerator(
            endpoint=endpoint,
            model=model,
            prompt_version=prompt_version,
            api_key=read_setting(api_key_setting) or None,
            allowed_capabilities=PLANNING_ALLOWED_CAPABILITIES,
            timeout_seconds=timeout,
            observer=observer,
        )
    return ModelRoute(
        provider=provider,
        model=model,
        prompt_version=prompt_version,
        generator=generator,
        allowed_capabilities=PLANNING_ALLOWED_CAPABILITIES,
        org_id=org_id,
        task_kind=task_kind,
    )


def _required_route_text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Model route {field_name} must be a non-empty string.")
    return value.strip()
