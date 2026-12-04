package gateway

import future.keywords.if
import future.keywords.in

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
	count(input.tables) > 0
	input.purpose == "analytical_read"
	some role in input.principal.roles
	lower(role) in {"viewer", "admin"}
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
