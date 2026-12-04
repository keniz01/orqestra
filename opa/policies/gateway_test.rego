package gateway

test_viewer_can_execute_read_query if {
	evaluate with input as {
		"principal": {
			"user_id": "user-1",
			"org_id": "org-1",
			"roles": ["viewer"],
		},
		"tenant_id": "org-1",
		"capability": "data.execute_read_query",
		"database_id": "analytics",
		"tables": ["customers"],
		"referenced_columns": [],
		"purpose": "analytical_read",
		"request_id": "decision-1",
	} == {
		"allowed": true,
		"reason": "Allowed by OPA policy.",
		"policy_version": "orqestra-gateway-v1",
		"decision_id": "decision-1",
		"masked_columns": [],
	}
}

test_unknown_role_is_denied if {
	result := evaluate with input as {
		"principal": {
			"user_id": "user-1",
			"org_id": "org-1",
			"roles": ["guest"],
		},
		"tenant_id": "org-1",
		"capability": "data.execute_read_query",
		"database_id": "analytics",
		"tables": ["customers"],
		"referenced_columns": [],
		"purpose": "analytical_read",
		"request_id": "decision-2",
	}
	result.allowed == false
	result.decision_id == "decision-2"
}

test_wrong_capability_is_denied if {
	result := evaluate with input as {
		"principal": {
			"user_id": "user-1",
			"org_id": "org-1",
			"roles": ["viewer"],
		},
		"tenant_id": "org-1",
		"capability": "data.write_query",
		"database_id": "analytics",
		"tables": ["customers"],
		"referenced_columns": [],
		"purpose": "analytical_read",
		"request_id": "decision-3",
	}
	result.allowed == false
	result.decision_id == "decision-3"
}

test_tenant_mismatch_is_denied if {
	result := evaluate with input as {
		"principal": {
			"user_id": "user-1",
			"org_id": "org-1",
			"roles": ["viewer"],
		},
		"tenant_id": "org-2",
		"capability": "data.execute_read_query",
		"database_id": "analytics",
		"tables": ["customers"],
		"purpose": "analytical_read",
		"request_id": "decision-4",
	}
	result.allowed == false
	result.decision_id == "decision-4"
}

test_unscoped_read_is_denied if {
	result := evaluate with input as {
		"principal": {
			"user_id": "user-1",
			"org_id": "org-1",
			"roles": ["viewer"],
		},
		"tenant_id": "org-1",
		"capability": "data.execute_read_query",
		"database_id": "analytics",
		"tables": [],
		"purpose": "analytical_read",
		"request_id": "decision-5",
	}
	result.allowed == false
	result.decision_id == "decision-5"
}
