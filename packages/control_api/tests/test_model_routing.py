from __future__ import annotations

import json

import pytest

import control_api.model_routing as model_routing
from control_api.model_routing import model_plan_provider_from_environment
from read_workflows import HttpTypedPlanGenerator, ReferenceTypedPlanGenerator

_SETTINGS = (
    "ORQESTRA_MODEL_ROUTES",
    "ORQESTRA_MODEL_ROUTES_FILE",
    "ORQESTRA_MODEL_PROVIDER",
    "ORQESTRA_MODEL_PROVIDER_FILE",
    "ORQESTRA_MODEL",
    "ORQESTRA_MODEL_FILE",
    "ORQESTRA_MODEL_ENDPOINT",
    "ORQESTRA_MODEL_ENDPOINT_FILE",
    "ORQESTRA_MODEL_API_KEY",
    "ORQESTRA_MODEL_API_KEY_FILE",
    "ORQESTRA_PROMPT_VERSION",
    "ORQESTRA_PROMPT_VERSION_FILE",
    "ORQESTRA_MODEL_TIMEOUT",
    "ORQESTRA_MODEL_TIMEOUT_FILE",
)


@pytest.fixture(autouse=True)
def _clean_model_settings(monkeypatch):
    for name in _SETTINGS:
        monkeypatch.delenv(name, raising=False)


def test_legacy_settings_build_one_default_route(monkeypatch):
    monkeypatch.setenv("ORQESTRA_MODEL_PROVIDER", "reference")
    monkeypatch.setenv("ORQESTRA_MODEL", "reference-v2")

    provider = model_plan_provider_from_environment(["org-1"])
    route = provider.route_for("org-1")

    assert route.org_id is None
    assert route.provider == "reference"
    assert route.model == "reference-v2"
    assert isinstance(route.generator, ReferenceTypedPlanGenerator)


def test_routes_select_per_tenant_with_a_default(monkeypatch):
    monkeypatch.setenv(
        "ORQESTRA_MODEL_ROUTES",
        json.dumps(
            {
                "routes": [
                    {"provider": "reference", "model": "default-v1"},
                    {
                        "org_id": "org-1",
                        "provider": "reference",
                        "model": "tenant-v1",
                    },
                ]
            }
        ),
    )

    provider = model_plan_provider_from_environment(["org-1", "org-2"])

    assert provider.route_for("org-1").model == "tenant-v1"
    assert provider.route_for("org-2").model == "default-v1"


def test_every_configured_tenant_must_resolve(monkeypatch):
    monkeypatch.setenv(
        "ORQESTRA_MODEL_ROUTES",
        json.dumps(
            {"routes": [{"org_id": "org-1", "provider": "reference", "model": "m"}]}
        ),
    )

    with pytest.raises(PermissionError, match="route"):
        model_plan_provider_from_environment(["org-1", "org-2"])


def test_duplicate_routes_are_rejected(monkeypatch):
    monkeypatch.setenv(
        "ORQESTRA_MODEL_ROUTES",
        json.dumps(
            {
                "routes": [
                    {"org_id": "org-1", "provider": "reference", "model": "a"},
                    {"org_id": "org-1", "provider": "reference", "model": "b"},
                ]
            }
        ),
    )

    with pytest.raises(ValueError, match="duplicate"):
        model_plan_provider_from_environment(["org-1"])


def test_unknown_provider_is_rejected(monkeypatch):
    monkeypatch.setenv(
        "ORQESTRA_MODEL_ROUTES",
        json.dumps({"routes": [{"provider": "carrier-pigeon", "model": "m"}]}),
    )

    with pytest.raises(ValueError, match="not allowlisted"):
        model_plan_provider_from_environment(["org-1"])


def test_http_route_requires_an_endpoint(monkeypatch):
    monkeypatch.setenv(
        "ORQESTRA_MODEL_ROUTES",
        json.dumps({"routes": [{"provider": "http", "model": "m"}]}),
    )

    with pytest.raises(ValueError, match="endpoint"):
        model_plan_provider_from_environment(["org-1"])


def test_reference_route_rejects_an_endpoint(monkeypatch):
    monkeypatch.setenv(
        "ORQESTRA_MODEL_ROUTES",
        json.dumps(
            {
                "routes": [
                    {
                        "provider": "reference",
                        "model": "m",
                        "endpoint": "http://model",
                    }
                ]
            }
        ),
    )

    with pytest.raises(ValueError, match="must not define an endpoint"):
        model_plan_provider_from_environment(["org-1"])


def test_unknown_route_fields_are_rejected(monkeypatch):
    monkeypatch.setenv(
        "ORQESTRA_MODEL_ROUTES",
        json.dumps(
            {"routes": [{"provider": "reference", "model": "m", "tenant": "org-1"}]}
        ),
    )

    with pytest.raises(ValueError, match="unknown fields"):
        model_plan_provider_from_environment(["org-1"])


def test_http_route_reads_the_api_key_from_its_secret_file(monkeypatch, tmp_path):
    secret = tmp_path / "model-key.txt"
    secret.write_text("from-file", encoding="utf-8")
    monkeypatch.setenv("ORQESTRA_MODEL_API_KEY_FILE", str(secret))
    monkeypatch.setenv(
        "ORQESTRA_MODEL_ROUTES",
        json.dumps(
            {
                "routes": [
                    {
                        "provider": "http",
                        "model": "m",
                        "endpoint": "http://model/plan",
                    }
                ]
            }
        ),
    )
    captured: dict[str, object] = {}

    class _Recorder:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def generate(self, principal, goal, context):
            raise NotImplementedError

    monkeypatch.setattr(model_routing, "HttpTypedPlanGenerator", _Recorder)

    model_plan_provider_from_environment(["org-1"])

    assert captured["api_key"] == "from-file"
    assert captured["endpoint"] == "http://model/plan"


def test_http_routes_use_distinct_generators(monkeypatch):
    monkeypatch.setenv(
        "ORQESTRA_MODEL_ROUTES",
        json.dumps(
            {
                "routes": [
                    {
                        "org_id": "org-1",
                        "provider": "http",
                        "model": "m",
                        "endpoint": "http://model/plan",
                    },
                    {
                        "org_id": "org-2",
                        "provider": "http",
                        "model": "m",
                        "endpoint": "http://model/plan",
                    },
                ]
            }
        ),
    )

    provider = model_plan_provider_from_environment(["org-1", "org-2"])

    assert provider.route_for("org-1").generator is not provider.route_for(
        "org-2"
    ).generator
    assert isinstance(provider.route_for("org-1").generator, HttpTypedPlanGenerator)
