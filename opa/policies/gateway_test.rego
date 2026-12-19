package gateway

base_input := {
	"principal": {
		"user_id": "user-1",
		"org_id": "org-1",
		"roles": ["viewer"],
	},
	"tenant_id": "org-1",
	"capability": "data.execute_read_query",
	"database_id": "analytics",
	"connector_id": "warehouse",
	"action": "read",
	"tables": ["customers"],
	"referenced_columns": [],
	"purpose": "analytical_read",
	"request_id": "decision-1",
}

test_viewer_can_execute_read_query if {
	evaluate with input as base_input == {
		"allowed": true,
		"reason": "Allowed by OPA policy.",
		"policy_version": "orqestra-gateway-v1",
		"decision_id": "decision-1",
		"masked_columns": [],
	}
}

test_unknown_role_is_denied if {
	result := evaluate with input as object.union(
		base_input,
		{"principal": {"user_id": "user-1", "org_id": "org-1", "roles": ["guest"]}},
	)
	result.allowed == false
	result.decision_id == "decision-1"
}

test_wrong_capability_is_denied if {
	result := evaluate with input as object.union(
		base_input,
		{"capability": "data.write_query"},
	)
	result.allowed == false
}

test_tenant_mismatch_is_denied if {
	result := evaluate with input as object.union(
		base_input,
		{"tenant_id": "org-2"},
	)
	result.allowed == false
}

test_unscoped_read_is_denied if {
	result := evaluate with input as object.union(base_input, {"tables": []})
	result.allowed == false
}

test_missing_connector_is_denied if {
	result := evaluate with input as object.union(base_input, {"connector_id": ""})
	result.allowed == false
}

test_non_read_action_is_denied if {
	result := evaluate with input as object.union(base_input, {"action": "write"})
	result.allowed == false
}

test_connector_denied_action_is_denied if {
	result := evaluate with input as base_input
		with data.connector_policies as {"warehouse": {"denied_actions": ["read"]}}
	result.allowed == false
}

test_connector_allowed_actions_allowlist_restricts_reads if {
	result := evaluate with input as base_input
		with data.connector_policies as {"warehouse": {"allowed_actions": ["write"]}}
	result.allowed == false
}

test_connector_allowed_actions_allowlist_permits_reads if {
	result := evaluate with input as base_input
		with data.connector_policies as {"warehouse": {"allowed_actions": ["read"]}}
	result.allowed == true
}

test_connector_policy_is_scoped_to_its_connector if {
	result := evaluate with input as base_input
		with data.connector_policies as {"other": {"denied_actions": ["read"]}}
	result.allowed == true
}
