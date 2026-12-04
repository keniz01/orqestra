from execution_kernel import CapabilityRequest, PolicyDecision, PolicyEvaluator


class StaticPolicyEvaluator(PolicyEvaluator):
    """Test-only policy fixture; production decisions come from OPA."""

    def __init__(
        self,
        *,
        allow_rules: tuple[dict[str, object], ...] = (),
        deny_rules: tuple[dict[str, object], ...] = (),
    ) -> None:
        self._allow_rules = allow_rules
        self._deny_rules = deny_rules

    def evaluate(self, request: CapabilityRequest) -> PolicyDecision:
        for rule in self._deny_rules:
            if self._matches(rule, request):
                return PolicyDecision(False, "Denied by policy.")
        matching = [rule for rule in self._allow_rules if self._matches(rule, request)]
        if not matching:
            return PolicyDecision(False, "No allow policy matched the capability.")
        masked_columns = frozenset(
            column
            for rule in matching
            for column in rule.get("masked_columns", ())
        )
        return PolicyDecision(True, "Allowed by policy.", masked_columns)

    @staticmethod
    def _matches(rule: dict[str, object], request: CapabilityRequest) -> bool:
        roles = {str(role).lower() for role in rule.get("roles", ())}
        tables = {str(table).lower() for table in rule.get("tables", ())}
        return (
            str(rule["capability"]) == request.capability
            and (
                rule.get("org_id") is None
                or str(rule["org_id"]) == request.principal.org_id
            )
            and (
                rule.get("database_id") is None
                or str(rule["database_id"]) == request.database_id
            )
            and (not roles or bool(roles & request.principal.roles))
            and (not tables or set(request.tables).issubset(tables))
        )
