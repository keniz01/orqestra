from __future__ import annotations

import pytest

from control_api.settings import (
    bounded_float_setting,
    bounded_int_setting,
    embedding_provider_from_environment,
    is_production_environment,
    read_setting,
    required_setting,
)
from memory_service import OllamaEmbeddingProvider


def test_secret_file_value_beats_environment(monkeypatch, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("from-file\n", encoding="utf-8")
    monkeypatch.setenv("ORQESTRA_EXAMPLE", "from-env")
    monkeypatch.setenv("ORQESTRA_EXAMPLE_FILE", str(secret))

    assert read_setting("ORQESTRA_EXAMPLE") == "from-file"


def test_environment_is_the_fallback_without_a_secret_file(monkeypatch):
    monkeypatch.delenv("ORQESTRA_EXAMPLE_FILE", raising=False)
    monkeypatch.setenv("ORQESTRA_EXAMPLE", "from-env")

    assert read_setting("ORQESTRA_EXAMPLE") == "from-env"


def test_empty_secret_file_falls_through_to_environment(monkeypatch, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("  \n", encoding="utf-8")
    monkeypatch.setenv("ORQESTRA_EXAMPLE", "from-env")
    monkeypatch.setenv("ORQESTRA_EXAMPLE_FILE", str(secret))

    assert read_setting("ORQESTRA_EXAMPLE") == "from-env"


def test_missing_secret_file_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setenv("ORQESTRA_EXAMPLE", "from-env")
    monkeypatch.setenv("ORQESTRA_EXAMPLE_FILE", str(tmp_path / "missing.txt"))

    with pytest.raises(FileNotFoundError):
        read_setting("ORQESTRA_EXAMPLE")


def test_unset_setting_reads_empty_and_required_setting_raises(monkeypatch):
    monkeypatch.delenv("ORQESTRA_EXAMPLE", raising=False)
    monkeypatch.delenv("ORQESTRA_EXAMPLE_FILE", raising=False)

    assert read_setting("ORQESTRA_EXAMPLE") == ""
    assert required_setting("ORQESTRA_EXAMPLE", default="fallback") == "fallback"
    with pytest.raises(ValueError, match="ORQESTRA_EXAMPLE is required"):
        required_setting("ORQESTRA_EXAMPLE")


def test_bounded_settings_reject_non_finite_and_out_of_range_values(monkeypatch):
    monkeypatch.setenv("ORQESTRA_TIMEOUT", "nan")
    with pytest.raises(ValueError, match="finite"):
        bounded_float_setting("ORQESTRA_TIMEOUT", minimum=0.1, maximum=10)

    monkeypatch.setenv("ORQESTRA_COUNT", "0")
    with pytest.raises(ValueError, match="between"):
        bounded_int_setting("ORQESTRA_COUNT", minimum=1, maximum=10)


def test_bounded_settings_accept_defaults_and_valid_values(monkeypatch):
    monkeypatch.setenv("ORQESTRA_TIMEOUT", "2.5")
    monkeypatch.setenv("ORQESTRA_COUNT", "3")

    assert bounded_float_setting("ORQESTRA_TIMEOUT", minimum=0.1, maximum=10) == 2.5
    assert bounded_int_setting("ORQESTRA_COUNT", minimum=1, maximum=10) == 3
    assert (
        bounded_int_setting(
            "ORQESTRA_DEFAULT_COUNT",
            default="4",
            minimum=1,
            maximum=10,
        )
        == 4
    )


@pytest.mark.parametrize(
    ("environment", "expected"),
    [
        ("production", True),
        ("prod", True),
        ("PRODUCTION", True),
        ("staging", False),
        ("", False),
    ],
)
def test_is_production_environment(monkeypatch, environment: str, expected: bool):
    monkeypatch.delenv("ORQESTRA_ENVIRONMENT_FILE", raising=False)
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", environment)

    assert is_production_environment() is expected


def test_embedding_provider_is_optional_outside_production(monkeypatch):
    monkeypatch.delenv("ORQESTRA_EMBEDDING_PROVIDER", raising=False)
    monkeypatch.delenv("ORQESTRA_EMBEDDING_PROVIDER_FILE", raising=False)
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", "staging")

    assert embedding_provider_from_environment() is None


def test_production_requires_an_embedding_provider(monkeypatch):
    monkeypatch.delenv("ORQESTRA_EMBEDDING_PROVIDER", raising=False)
    monkeypatch.delenv("ORQESTRA_EMBEDDING_PROVIDER_FILE", raising=False)
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", "production")

    with pytest.raises(ValueError, match="required in production"):
        embedding_provider_from_environment()


def test_production_embedding_provider_constructs_from_settings(monkeypatch):
    monkeypatch.setenv("ORQESTRA_ENVIRONMENT", "production")
    monkeypatch.setenv("ORQESTRA_EMBEDDING_PROVIDER", "ollama")
    monkeypatch.delenv("ORQESTRA_EMBEDDING_PROVIDER_FILE", raising=False)

    provider = embedding_provider_from_environment()

    assert isinstance(provider, OllamaEmbeddingProvider)


def test_unknown_embedding_provider_is_rejected(monkeypatch):
    monkeypatch.setenv("ORQESTRA_EMBEDDING_PROVIDER", "carrier-pigeon")
    monkeypatch.delenv("ORQESTRA_EMBEDDING_PROVIDER_FILE", raising=False)

    with pytest.raises(ValueError, match="not allowlisted"):
        embedding_provider_from_environment()


def test_temporal_tls_ca_builds_client_tls_config(monkeypatch, tmp_path):
    from temporalio.client import TLSConfig

    from control_api.settings import temporal_settings_from_environment

    ca = tmp_path / "ca.crt"
    ca.write_bytes(b"ca-certificate")
    monkeypatch.setenv("ORQESTRA_WORKFLOW_BACKEND", "temporal")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_ADDRESS", "temporal:7233")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS", "true")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS_CA_FILE", str(ca))

    settings = temporal_settings_from_environment()

    config = settings.tls_config
    assert isinstance(config, TLSConfig)
    assert config.server_root_ca_cert == b"ca-certificate"
    assert config.domain == "temporal"


def test_temporal_tls_without_ca_uses_the_system_trust_store(monkeypatch):
    from control_api.settings import temporal_settings_from_environment

    monkeypatch.setenv("ORQESTRA_WORKFLOW_BACKEND", "temporal")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS", "true")
    monkeypatch.delenv("ORQESTRA_TEMPORAL_TLS_CA_FILE", raising=False)

    assert temporal_settings_from_environment().tls_config is True


def test_temporal_tls_ca_requires_tls(monkeypatch, tmp_path):
    from control_api.settings import temporal_settings_from_environment

    ca = tmp_path / "ca.crt"
    ca.write_bytes(b"ca-certificate")
    monkeypatch.setenv("ORQESTRA_WORKFLOW_BACKEND", "temporal")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS", "false")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS_CA_FILE", str(ca))

    with pytest.raises(ValueError, match="requires ORQESTRA_TEMPORAL_TLS"):
        temporal_settings_from_environment()


def test_temporal_tls_ca_must_be_readable(monkeypatch, tmp_path):
    from control_api.settings import temporal_settings_from_environment

    monkeypatch.setenv("ORQESTRA_WORKFLOW_BACKEND", "temporal")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS", "true")
    monkeypatch.setenv(
        "ORQESTRA_TEMPORAL_TLS_CA_FILE", str(tmp_path / "missing.crt")
    )

    with pytest.raises(ValueError, match="not readable"):
        temporal_settings_from_environment()


def test_temporal_tls_client_certificate_builds_mutual_tls_config(monkeypatch, tmp_path):
    from temporalio.client import TLSConfig

    from control_api.settings import temporal_settings_from_environment

    ca = tmp_path / "ca.crt"
    ca.write_bytes(b"ca-certificate")
    cert = tmp_path / "client.crt"
    cert.write_bytes(b"client-certificate")
    key = tmp_path / "client.key"
    key.write_bytes(b"client-key")
    monkeypatch.setenv("ORQESTRA_WORKFLOW_BACKEND", "temporal")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_ADDRESS", "temporal:7233")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS", "true")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS_CA_FILE", str(ca))
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS_CLIENT_CERT_FILE", str(cert))
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS_CLIENT_KEY_FILE", str(key))

    config = temporal_settings_from_environment().tls_config

    assert isinstance(config, TLSConfig)
    assert config.server_root_ca_cert == b"ca-certificate"
    assert config.client_cert == b"client-certificate"
    assert config.client_private_key == b"client-key"


def test_temporal_tls_client_certificate_requires_key_and_tls(monkeypatch, tmp_path):
    from control_api.settings import temporal_settings_from_environment

    cert = tmp_path / "client.crt"
    cert.write_bytes(b"client-certificate")
    monkeypatch.setenv("ORQESTRA_WORKFLOW_BACKEND", "temporal")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS", "true")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS_CLIENT_CERT_FILE", str(cert))
    monkeypatch.delenv("ORQESTRA_TEMPORAL_TLS_CLIENT_KEY_FILE", raising=False)

    with pytest.raises(ValueError, match="together"):
        temporal_settings_from_environment()

    key = tmp_path / "client.key"
    key.write_bytes(b"client-key")
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS_CLIENT_KEY_FILE", str(key))
    monkeypatch.setenv("ORQESTRA_TEMPORAL_TLS", "false")

    with pytest.raises(ValueError, match="requires ORQESTRA_TEMPORAL_TLS"):
        temporal_settings_from_environment()
