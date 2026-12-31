"""Server-owned connector secret and egress policy contracts."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit


@dataclass(frozen=True, slots=True)
class SecretReference:
    """A server-owned identifier for credentials held outside request data."""

    name: str
    version: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("secret name must be a non-empty string")
        object.__setattr__(self, "name", self.name.strip())
        if self.version is not None:
            if not isinstance(self.version, str) or not self.version.strip():
                raise ValueError("secret version must be non-empty when provided")
            object.__setattr__(self, "version", self.version.strip())


class SecretResolver(Protocol):
    """Server-owned boundary for resolving a secret reference."""

    async def resolve(self, reference: SecretReference) -> Mapping[str, str]:
        ...


class SecretsManagerUnavailableError(RuntimeError):
    """Raised when the configured secret manager cannot resolve a reference."""


class Boto3SecretsManagerResolver:
    """Resolve JSON connector credentials from AWS Secrets Manager."""

    def __init__(self, *, client: Any | None = None) -> None:
        self._client = client

    async def resolve(self, reference: SecretReference) -> Mapping[str, str]:
        try:
            from botocore.exceptions import BotoCoreError, ClientError
        except ImportError as exc:
            raise RuntimeError(
                "botocore is required for the AWS Secrets Manager adapter."
            ) from exc
        try:
            response = await asyncio.to_thread(
                self._get_secret,
                reference,
            )
        except (BotoCoreError, ClientError) as exc:
            raise SecretsManagerUnavailableError(
                "Connector secret is unavailable."
            ) from exc
        payload = response.get("SecretString")
        if payload is None:
            binary = response.get("SecretBinary")
            if isinstance(binary, bytes):
                try:
                    payload = binary.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise SecretsManagerUnavailableError(
                        "Connector secret is not valid UTF-8."
                    ) from exc
        if not isinstance(payload, str):
            raise SecretsManagerUnavailableError(
                "Connector secret has no supported value."
            )
        try:
            decoded = json.loads(payload)
        except (TypeError, ValueError) as exc:
            raise SecretsManagerUnavailableError(
                "Connector secret is not valid JSON."
            ) from exc
        if not isinstance(decoded, Mapping) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in decoded.items()
        ):
            raise SecretsManagerUnavailableError(
                "Connector secret must be a JSON object of strings."
            )
        return dict(decoded)

    def _get_secret(self, reference: SecretReference) -> Mapping[str, object]:
        if self._client is None:
            self._client = self._build_client()
        request: dict[str, str] = {"SecretId": reference.name}
        if reference.version is not None:
            request["VersionId"] = reference.version
        response = self._client.get_secret_value(**request)
        if not isinstance(response, Mapping):
            raise SecretsManagerUnavailableError("Secret manager response is malformed.")
        return response

    @staticmethod
    def _build_client() -> Any:
        try:
            import boto3
        except ImportError as exc:
            raise RuntimeError(
                "boto3 is required for the AWS Secrets Manager adapter."
            ) from exc
        kwargs: dict[str, str] = {}
        endpoint_url = os.getenv("ORQESTRA_AWS_ENDPOINT_URL")
        if endpoint_url:
            kwargs["endpoint_url"] = endpoint_url
        access_key = os.getenv("ORQESTRA_AWS_ACCESS_KEY_ID")
        if access_key:
            kwargs["aws_access_key_id"] = access_key
        secret_key = os.getenv("ORQESTRA_AWS_SECRET_ACCESS_KEY")
        if secret_key:
            kwargs["aws_secret_access_key"] = secret_key
        return boto3.client("secretsmanager", **kwargs)


@dataclass(frozen=True, slots=True)
class EgressPolicy:
    """Explicit allowlist of server-owned connector targets and endpoints."""

    allowed_targets: frozenset[str] = frozenset()
    allowed_hosts: frozenset[str] = frozenset()
    allowed_ports: frozenset[int] = frozenset()

    def __post_init__(self) -> None:
        normalized = frozenset(
            target.strip()
            for target in self.allowed_targets
            if isinstance(target, str) and target.strip()
        )
        hosts = frozenset(
            host.strip().lower()
            for host in self.allowed_hosts
            if isinstance(host, str) and host.strip()
        )
        ports = frozenset(self.allowed_ports)
        if not normalized and not hosts:
            raise ValueError("egress policy must allow at least one target or host")
        if any(not isinstance(port, int) or not 1 <= port <= 65535 for port in ports):
            raise ValueError("egress policy ports must be between 1 and 65535")
        object.__setattr__(self, "allowed_targets", normalized)
        object.__setattr__(self, "allowed_hosts", hosts)
        object.__setattr__(self, "allowed_ports", ports)

    def allows(self, target: str) -> bool:
        parsed = urlsplit(target)
        if parsed.username is not None or parsed.password is not None:
            return False
        if target in self.allowed_targets:
            return True
        hostname = parsed.hostname
        if hostname is None or hostname.lower() not in self.allowed_hosts:
            return False
        try:
            port = parsed.port
        except ValueError:
            return False
        if self.allowed_ports and port not in self.allowed_ports:
            return False
        return True
