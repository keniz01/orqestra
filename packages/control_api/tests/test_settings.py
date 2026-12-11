from __future__ import annotations

import pytest

from control_api.settings import (
    is_production_environment,
    read_setting,
    required_setting,
)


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
