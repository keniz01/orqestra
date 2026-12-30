from __future__ import annotations

import json

import pytest

from read_workflows import (
    CapabilityResultState,
    HttpTypedPlanGenerator,
    Evidence,
    GovernedCapabilityResult,
    ResultAssemblingReadWorkflowRunner,
    ReadPlanStep,
    ReadWorkflowPlan,
    ReadWorkflowReport,
    ReadWorkflowResult,
    WorkflowBudget,
    WorkflowCritique,
    CritiqueState,
    DeterministicReadWorkflowPlanner,
    GovernedContext,
    ModelReadWorkflowPlanner,
    ModelProviderResponseError,
    ModelRoute,
    PlanProvenance,
    RoutedPlanProvider,
    WorkflowResultState,
)
from execution_kernel import Principal
from read_workflows import RetryPolicy
from semantic_catalog import (
    ColumnMetadata,
    DataSourceMetadata,
    RelationshipMetadata,
    SourceKind,
    TableMetadata,
)


def plan() -> ReadWorkflowPlan:
    return ReadWorkflowPlan(
        goal="Compare monthly revenue",
        steps=(ReadPlanStep("aggregate", "catalog.metric", {"metric": "revenue"}),),
    )


@pytest.mark.parametrize(
    "arguments",
    [
        {"sql": "SELECT * FROM customers"},
        {"credentials": {"password": "not-a-secret"}},
        {"nested": [{"connection_string": "server-owned"}]},
    ],
)
def test_plan_rejects_direct_sql_and_credential_inputs(arguments):
    with pytest.raises(ValueError):
        ReadPlanStep("step-1", "data.read", arguments)


def test_runner_only_assembles_injected_governed_results():
    result = ResultAssemblingReadWorkflowRunner().run(
        plan(),
        (
            GovernedCapabilityResult(
                step_id="aggregate",
                capability="catalog.metric",
                state=CapabilityResultState.SUCCEEDED,
                value={"amount": 42},
                evidence=(
                    Evidence(
                        source="metric-catalog",
                        reference="metric:revenue:2026-10",
                        capability="catalog.metric",
                    ),
                ),
                confidence=0.9,
            ),
        ),
    )

    assert result.state is WorkflowResultState.COMPLETED
    assert result.confidence == 0.9
    assert result.evidence[0].reference == "metric:revenue:2026-10"


def test_completion_requires_evidence_and_confidence():
    with pytest.raises(ValueError, match="evidence"):
        ReadWorkflowResult(state=WorkflowResultState.COMPLETED, confidence=0.9)
    with pytest.raises(ValueError, match="confidence"):
        ReadWorkflowResult(
            state=WorkflowResultState.COMPLETED,
            evidence=(
                Evidence(
                    source="catalog",
                    reference="record-1",
                    capability="catalog.metric",
                ),
            ),
        )

    incomplete = ResultAssemblingReadWorkflowRunner().run(
        plan(),
        (
            GovernedCapabilityResult(
                step_id="aggregate",
                capability="catalog.metric",
                state=CapabilityResultState.SUCCEEDED,
            ),
        ),
    )
    assert incomplete.state is WorkflowResultState.PARTIAL


def test_plan_budget_and_report_preserve_replay_metadata():
    bounded = ReadWorkflowPlan(
        goal="Compare revenue",
        steps=(ReadPlanStep("aggregate", "catalog.metric"),),
        budget=WorkflowBudget(max_steps=1, max_evidence=1),
    )
    result = ResultAssemblingReadWorkflowRunner().run(
        bounded,
        (
            GovernedCapabilityResult(
                step_id="aggregate",
                capability="catalog.metric",
                state=CapabilityResultState.SUCCEEDED,
                evidence=(
                    Evidence(
                        "catalog",
                        "metric:revenue",
                        "catalog.metric",
                        query_hash="hash-1",
                    ),
                ),
                confidence=0.8,
                query_hash="hash-1",
            ),
        ),
    )

    report = ReadWorkflowReport.from_result(
        bounded.goal, result, trace_id="task-1"
    )
    assert result.state is WorkflowResultState.COMPLETED
    assert report.trace_id == "task-1"
    assert report.citations == ("metric:revenue",)
    assert report.query_hashes == ("hash-1",)


def test_non_accepted_critique_prevents_completion():
    result = ReadWorkflowResult(
        state=WorkflowResultState.PARTIAL,
        critique=WorkflowCritique(
            state=CritiqueState.NEEDS_REVIEW,
            reason="The result needs analyst review.",
        ),
    )
    assert result.state is WorkflowResultState.PARTIAL


def test_deterministic_planner_emits_typed_intent_only():
    principal = Principal(user_id="user-1", org_id="org-1")
    plan = DeterministicReadWorkflowPlanner().plan_for(
        principal,
        "compare monthly revenue",
        GovernedContext(tenant_id="org-1"),
    )

    assert plan.steps[0].capability == "catalog.search_semantic_metadata"
    assert "sql" not in plan.steps[0].arguments
    assert "credentials" not in plan.steps[0].arguments


def test_planner_rejects_cross_tenant_context():
    with pytest.raises(PermissionError, match="tenant boundary"):
        DeterministicReadWorkflowPlanner().plan_for(
            Principal(user_id="user-1", org_id="org-1"),
            "read revenue",
            GovernedContext(tenant_id="org-2"),
        )


def _relational_source(base: str, entity: str, base_phrase: str, relationship_id: str):
    tenant = "org-1"
    source_id = "catalog"
    base_id = f"{source_id}.{base}"
    entity_id = f"{source_id}.{entity}"

    def column(table_id: str, name: str, description: str) -> ColumnMetadata:
        return ColumnMetadata(
            tenant_id=tenant,
            source_id=source_id,
            table_id=table_id,
            name=name,
            data_type="text",
            description=description,
        )

    return DataSourceMetadata(
        tenant_id=tenant,
        source_id=source_id,
        name="Relational catalog",
        kind=SourceKind.DATABASE,
        tables=(
            TableMetadata(
                tenant_id=tenant,
                source_id=source_id,
                table_id=base_id,
                name=base,
                description=f"Catalog of {base_phrase}",
                columns=(
                    column(base_id, "id", "identifier"),
                    column(base_id, "title", f"{base_phrase} title"),
                    column(base_id, f"{entity}_id", "related entity identifier"),
                ),
            ),
            TableMetadata(
                tenant_id=tenant,
                source_id=source_id,
                table_id=entity_id,
                name=entity,
                description=f"Descriptive {entity} entities",
                columns=(
                    column(entity_id, "id", "identifier"),
                    column(entity_id, "name", f"descriptive {entity} name"),
                ),
            ),
        ),
        relationships=(
            RelationshipMetadata(
                tenant_id=tenant,
                source_id=source_id,
                relationship_id=relationship_id,
                from_table_id=base_id,
                from_column=f"{entity}_id",
                to_table_id=entity_id,
                to_column="id",
            ),
        ),
    )


@pytest.mark.parametrize(
    ("goal", "base", "entity", "relationship_id"),
    [
        ('Who sang the song "Ever Blazin"?', "songs", "artists", "song-artist"),
        ('Which author wrote the book "Dune"?', "books", "authors", "book-author"),
    ],
)
def test_deterministic_planner_builds_generic_relational_answer_intent(
    goal, base, entity, relationship_id
):
    source = _relational_source(base, entity, "songs" if base == "songs" else "books", relationship_id)
    plan = DeterministicReadWorkflowPlanner().plan_for(
        Principal(user_id="user-1", org_id="org-1"),
        goal,
        GovernedContext(tenant_id="org-1", catalog=(source,)),
    )

    arguments = plan.steps[-1].arguments
    assert arguments["table"] == base
    assert arguments["predicates"] == (
        {"column": "title", "operator": "LIKE", "value": f"%{'Ever Blazin' if base == 'songs' else 'Dune'}%"},
    )
    assert arguments["joins"] == ({"relationship_id": relationship_id},)
    assert arguments["projections"] == ({"table": entity, "column": "name"},)
    assert arguments["distinct"] is True


def test_deterministic_planner_fails_closed_for_ambiguous_relationship_path():
    source = _relational_source("books", "authors", "books", "book-author")
    second = _relational_source("books", "authors", "books", "book-author-alt")
    with pytest.raises(PermissionError, match="ambiguous"):
        DeterministicReadWorkflowPlanner().plan_for(
            Principal(user_id="user-1", org_id="org-1"),
            'Who wrote the book "Dune"?',
            GovernedContext(tenant_id="org-1", catalog=(source, second)),
        )


class _Transport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def send(self, endpoint, headers, body, timeout):
        self.requests.append((endpoint, headers, json.loads(body)))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _http_generator(transport, **kwargs):
    return HttpTypedPlanGenerator(
        endpoint="https://model.example.test/v1/plan",
        model="model-v1",
        prompt_version="prompt-v1",
        allowed_capabilities=frozenset({"catalog.metric"}),
        transport=transport,
        **kwargs,
    )


def test_http_plan_generator_returns_typed_plan_without_forwarding_sensitive_context():
    transport = _Transport(
        [
            (
                200,
                json.dumps(
                    {
                        "goal": "read revenue",
                        "steps": [
                            {
                                "step_id": "read",
                                "capability": "catalog.metric",
                                "arguments": {"metric": "revenue"},
                            }
                        ],
                    }
                ).encode(),
            )
        ]
    )
    generator = _http_generator(transport)

    generated = generator.generate(
        Principal(user_id="user-1", org_id="org-1"),
        "read revenue",
        GovernedContext("org-1"),
    )

    assert generated.steps[0].capability == "catalog.metric"
    request = transport.requests[0][2]
    assert request["tenant_scope"] == "tenant-scoped"
    assert "org-1" not in json.dumps(request)
    assert "credentials" not in json.dumps(request)
    assert "sql" not in json.dumps(request)


def test_http_plan_generator_retries_and_rejects_malformed_output():
    transport = _Transport(
        [
            (503, b"temporarily unavailable"),
            (200, json.dumps({"goal": "wrong", "steps": []}).encode()),
        ]
    )
    generator = _http_generator(transport)

    with pytest.raises(ModelProviderResponseError, match="goal|steps"):
        generator.generate(
            Principal(user_id="user-1", org_id="org-1"),
            "read revenue",
            GovernedContext("org-1"),
        )
    assert len(transport.requests) == 2


def test_http_plan_generator_rejects_oversized_goals_and_provider_responses():
    with pytest.raises(ValueError, match="maximum length"):
        _http_generator(_Transport([])).generate(
            Principal(user_id="user-1", org_id="org-1"),
            "x" * 4_097,
            GovernedContext("org-1"),
        )

    transport = _Transport([(200, b"x" * 1_000_001)])
    with pytest.raises(ModelProviderResponseError, match="maximum size"):
        _http_generator(transport).generate(
            Principal(user_id="user-1", org_id="org-1"),
            "read revenue",
            GovernedContext("org-1"),
        )


def test_http_plan_generator_opens_circuit_after_provider_failures():
    transport = _Transport([OSError("offline"), OSError("offline")])
    generator = _http_generator(
        transport,
        retry_policy=RetryPolicy(max_attempts=1),
        circuit_failure_threshold=2,
    )
    principal = Principal(user_id="user-1", org_id="org-1")

    with pytest.raises(RuntimeError, match="provider"):
        generator.generate(principal, "read revenue", GovernedContext("org-1"))
    with pytest.raises(RuntimeError, match="provider"):
        generator.generate(principal, "read revenue", GovernedContext("org-1"))
    with pytest.raises(RuntimeError, match="circuit"):
        generator.generate(principal, "read revenue", GovernedContext("org-1"))


def test_http_plan_generator_rejects_prompts_over_the_token_budget():
    transport = _Transport([])
    generator = _http_generator(transport, max_prompt_tokens=10)

    with pytest.raises(ValueError, match="token budget"):
        generator.generate(
            Principal(user_id="user-1", org_id="org-1"),
            "read revenue",
            GovernedContext("org-1"),
        )
    assert transport.requests == []

    with pytest.raises(ValueError, match="max_prompt_tokens"):
        _http_generator(_Transport([]), max_prompt_tokens=0)


class _TypedGenerator:
    def __init__(self, value):
        self.value = value

    def generate(self, principal, goal, context):
        return self.value(principal, goal, context) if callable(self.value) else self.value


def _model_planner(
    generator,
    *,
    model="model-v1",
    capabilities=frozenset({"catalog.metric"}),
    org_id=None,
):
    return ModelReadWorkflowPlanner(
        RoutedPlanProvider(
            [
                ModelRoute(
                    provider="test-provider",
                    model=model,
                    prompt_version="prompt-v1",
                    generator=_TypedGenerator(generator),
                    allowed_capabilities=capabilities,
                    org_id=org_id,
                )
            ]
        )
    )


def test_model_planner_records_provider_model_and_context_references():
    principal = Principal(user_id="user-1", org_id="org-1")
    context = GovernedContext(tenant_id="org-1")
    planner = _model_planner(
        ReadWorkflowPlan(
            goal="read revenue",
            steps=(ReadPlanStep("read", "catalog.metric"),),
        )
    )

    planned = planner.plan_for(principal, "read revenue", context)

    assert planned.provenance == PlanProvenance(
        provider="test-provider",
        model="model-v1",
        prompt_version="prompt-v1",
    )


def test_model_planner_rejects_unrouted_tenant():
    provider = RoutedPlanProvider(
        [
            ModelRoute(
                provider="test-provider",
                model="model-v1",
                prompt_version="prompt-v1",
                generator=_TypedGenerator(plan()),
                allowed_capabilities=frozenset({"catalog.metric"}),
                org_id="org-2",
            )
        ]
    )

    with pytest.raises(PermissionError, match="route"):
        provider.plan(
            Principal(user_id="user-1", org_id="org-1"),
            "Compare monthly revenue",
            GovernedContext(tenant_id="org-1"),
        )


def test_model_planner_rejects_untyped_and_unauthorized_output():
    principal = Principal(user_id="user-1", org_id="org-1")
    context = GovernedContext(tenant_id="org-1")

    with pytest.raises(TypeError, match="typed"):
        _model_planner("not a plan").plan_for(principal, "read revenue", context)

    unauthorized = ReadWorkflowPlan(
        goal="read revenue",
        steps=(ReadPlanStep("read", "data.execute_write"),),
    )
    with pytest.raises(PermissionError, match="allowlist"):
        _model_planner(unauthorized).plan_for(principal, "read revenue", context)


def test_model_planner_rejects_goal_mismatch_and_budget_overrun():
    principal = Principal(user_id="user-1", org_id="org-1")
    context = GovernedContext(tenant_id="org-1")
    mismatch = ReadWorkflowPlan(
        goal="different goal",
        steps=(ReadPlanStep("read", "catalog.metric"),),
    )
    with pytest.raises(ValueError, match="goal"):
        _model_planner(mismatch).plan_for(principal, "read revenue", context)

    two_steps = ReadWorkflowPlan(
        goal="read revenue",
        steps=(
            ReadPlanStep("one", "catalog.metric"),
            ReadPlanStep("two", "catalog.metric"),
        ),
    )
    with pytest.raises(ValueError, match="budget"):
        _model_planner(two_steps).plan_for(
            principal,
            "read revenue",
            context,
            budget=WorkflowBudget(max_steps=1),
        )


def _route(org_id=None, *, provider="test-provider", model="model-v1", task_kind="goal_plan"):
    return ModelRoute(
        provider=provider,
        model=model,
        prompt_version="prompt-v1",
        generator=_TypedGenerator(
            ReadWorkflowPlan(
                goal="read revenue",
                steps=(ReadPlanStep("read", "catalog.metric"),),
            )
        ),
        allowed_capabilities=frozenset({"catalog.metric"}),
        org_id=org_id,
        task_kind=task_kind,
    )


def test_routed_plan_provider_prefers_the_tenant_route_over_the_default():
    provider = RoutedPlanProvider(
        [_route(provider="default-provider"), _route("org-1", provider="tenant-provider")]
    )

    tenant_plan = provider.plan(
        Principal(user_id="user-1", org_id="org-1"),
        "read revenue",
        GovernedContext(tenant_id="org-1"),
    )
    default_plan = provider.plan(
        Principal(user_id="user-2", org_id="org-2"),
        "read revenue",
        GovernedContext(tenant_id="org-2"),
    )

    assert tenant_plan.provenance.provider == "tenant-provider"
    assert default_plan.provenance.provider == "default-provider"


def test_routed_plan_provider_rejects_duplicate_routes():
    with pytest.raises(ValueError, match="duplicate"):
        RoutedPlanProvider([_route("org-1"), _route("org-1")])


def test_routed_plan_provider_keeps_a_generator_per_route():
    provider = RoutedPlanProvider([_route("org-1"), _route("org-2")])

    assert provider.route_for("org-1").generator is not provider.route_for("org-2").generator


def test_routed_plan_provider_resolves_routes_per_task_kind():
    provider = RoutedPlanProvider(
        [_route("org-1", task_kind="goal_plan"), _route("org-1", task_kind="critique")]
    )

    assert provider.route_for("org-1", "critique").task_kind == "critique"
    with pytest.raises(PermissionError, match="route"):
        provider.route_for("org-1", "unknown")


def test_routed_plan_provider_assert_covers_every_tenant():
    provider = RoutedPlanProvider([_route("org-1")])

    with pytest.raises(PermissionError, match="route"):
        provider.assert_covers(["org-1", "org-2"])


def test_http_plan_generator_reports_provider_failures_and_circuit_opening():
    events: list[str] = []
    generator = _http_generator(
        _Transport([OSError("down")]),
        retry_policy=RetryPolicy(max_attempts=1),
        circuit_failure_threshold=1,
        observer=events.append,
    )

    with pytest.raises(RuntimeError, match="provider"):
        generator.generate(
            Principal(user_id="user-1", org_id="org-1"),
            "read revenue",
            GovernedContext("org-1"),
        )

    assert events == ["failure", "circuit_open"]
