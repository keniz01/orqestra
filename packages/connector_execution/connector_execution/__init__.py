"""Credential-free asynchronous connector execution contracts."""

from .contracts import (
    BoundExecutionRequest,
    CancellationToken,
    ConnectorBinding,
    ConnectorCancelledError,
    ConnectorIdentity,
    ConnectorTimeoutError,
    ExecutionRequest,
    ExecutionResult,
    ExecutionTimeout,
)
from .registry import (
    ConnectorBindingRegistry,
    ConnectorRegistry,
    ConnectorResolutionError,
)
from .runner import AsyncConnector, AsyncConnectorRunner
from .integration import GovernedConnectorRunner
from .http_api import AsyncHttpApiConnector, HttpTransport
from .mysql import AsyncMySQLConnector, execute_read_only_mysql_statement
from .postgres import AsyncPostgresConnector, execute_read_only_statement
from .security import (
    Boto3SecretsManagerResolver,
    EgressPolicy,
    SecretReference,
    SecretResolver,
    SecretsManagerUnavailableError,
)

__all__ = [
    "AsyncConnector",
    "AsyncConnectorRunner",
    "AsyncHttpApiConnector",
    "AsyncMySQLConnector",
    "AsyncPostgresConnector",
    "Boto3SecretsManagerResolver",
    "BoundExecutionRequest",
    "CancellationToken",
    "ConnectorBinding",
    "ConnectorBindingRegistry",
    "ConnectorCancelledError",
    "ConnectorIdentity",
    "ConnectorRegistry",
    "ConnectorResolutionError",
    "ConnectorTimeoutError",
    "ExecutionRequest",
    "ExecutionResult",
    "ExecutionTimeout",
    "EgressPolicy",
    "GovernedConnectorRunner",
    "HttpTransport",
    "SecretReference",
    "SecretResolver",
    "SecretsManagerUnavailableError",
    "execute_read_only_mysql_statement",
    "execute_read_only_statement",
]
