"""Transport-independent governed data execution primitives."""

from .contracts import (
    AuditEvent,
    CapabilityRequest,
    CancellationToken,
    DelegationContext,
    DirectoryConflict,
    DirectoryGroup,
    DirectoryUser,
    ExecutionContext,
    ExecutionCancelled,
    ExecutionTimedOut,
    Principal,
    QueryPlan,
    QueryResult,
    TenantBinding,
)
from .capabilities import CapabilityError, CapabilityRegistry, CapabilitySpec
from .guardrail import PromptGuardrail, PromptGuardrailViolation
from .delegation import (
    AgentIdentity,
    AgentRegistry,
    DelegationClaims,
    DelegationDenied,
    DelegationTokenError,
    DelegationTokenIssuer,
    DelegationTokenVerifier,
    VerifiedDelegation,
)
from .mcp import GOVERNED_READ_CAPABILITY, McpGovernedReadServer
from .engine import (
    ApprovalChecker,
    CancellableQueryExecutor,
    ExecutionKernel,
    ExecutionLimits,
    QueryExecutor,
)
from .policy import (
    DecisionProvenance,
    PolicyDecision,
    PolicyEvaluator,
)
from .policy_service import PolicyDecisionRequest, PolicyDecisionResponse, PolicyService
from .opa_policy_service import OpaPolicyEvaluator, OpaPolicyService
from .sql import SqlValidationError, validate_read_query
from .tenant import (
    BindingEventReader,
    BindingChangeEvent,
    TenantBindingRegistry,
    TenantBindingRepository,
    TenantResolutionError,
    VersionedTenantBindingCache,
    set_tenant_context,
)
from .tenant_invalidation import (
    BindingChangeNotification,
    TenantBindingInvalidationManager,
    TenantBindingInvalidationSubscriber,
    TenantBindingReconciler,
)

__all__ = [
    "AuditEvent",
    "BindingChangeEvent",
    "BindingEventReader",
    "ApprovalChecker",
    "CapabilityRequest",
    "CapabilityError",
    "CapabilityRegistry",
    "CapabilitySpec",
    "DecisionProvenance",
    "CancellationToken",
    "CancellableQueryExecutor",
    "AgentIdentity",
    "AgentRegistry",
    "DelegationClaims",
    "DelegationContext",
    "DirectoryConflict",
    "DirectoryGroup",
    "DirectoryUser",
    "DelegationDenied",
    "DelegationTokenError",
    "DelegationTokenIssuer",
    "DelegationTokenVerifier",
    "GOVERNED_READ_CAPABILITY",
    "McpGovernedReadServer",
    "VerifiedDelegation",
    "ExecutionContext",
    "ExecutionCancelled",
    "ExecutionKernel",
    "ExecutionLimits",
    "PolicyDecision",
    "PolicyDecisionRequest",
    "PolicyDecisionResponse",
    "PolicyEvaluator",
    "PolicyService",
    "OpaPolicyEvaluator",
    "OpaPolicyService",
    "Principal",
    "PromptGuardrail",
    "PromptGuardrailViolation",
    "QueryPlan",
    "QueryResult",
    "QueryExecutor",
    "SqlValidationError",
    "TenantBinding",
    "TenantBindingRegistry",
    "TenantBindingRepository",
    "TenantResolutionError",
    "VersionedTenantBindingCache",
    "set_tenant_context",
    "BindingChangeNotification",
    "TenantBindingInvalidationManager",
    "TenantBindingInvalidationSubscriber",
    "TenantBindingReconciler",
    "ExecutionTimedOut",
    "validate_read_query",
]
