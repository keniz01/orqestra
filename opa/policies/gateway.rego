package gateway

import future.keywords.if
import future.keywords.in

# Per-connector action policy is ops-owned OPA data:
#   connector_policies[<connector_id>].allowed_actions  # when present, an allowlist
#   connector_policies[<connector_id>].denied_actions   # always denied
# Absent data keeps the default read-only behavior; deny always wins.

default evaluate := {
	"allowed": false,
	"reason": "No allow policy matched.",
	"policy_version": "orqestra-gateway-v1",
	"decision_id": "no-request",
	"masked_columns": [],
}

allow if {
	input.principal.user_id != ""
	input.principal.org_id != ""
	input.tenant_id != ""
	input.tenant_id == input.principal.org_id
	input.capability == "data.execute_read_query"
	input.database_id != ""
	input.connector_id != ""
	input.action == "read"
	count(input.tables) > 0
	input.purpose == "analytical_read"
	some role in input.principal.roles
	lower(role) in {"viewer", "admin"}
	not connector_action_denied
	connector_action_allowed
}

connector_action_denied if {
	input.action in data.connector_policies[input.connector_id].denied_actions
}

connector_action_allowed if {
	not data.connector_policies[input.connector_id].allowed_actions
}

connector_action_allowed if {
	input.action in data.connector_policies[input.connector_id].allowed_actions
}

evaluate := result if {
	allow
	result := {
		"allowed": true,
		"reason": "Allowed by OPA policy.",
		"policy_version": "orqestra-gateway-v1",
		"decision_id": input.request_id,
		"masked_columns": [],
	}
}

evaluate := result if {
	not allow
	result := {
		"allowed": false,
		"reason": "No allow policy matched.",
		"policy_version": "orqestra-gateway-v1",
		"decision_id": input.request_id,
		"masked_columns": [],
	}
}
