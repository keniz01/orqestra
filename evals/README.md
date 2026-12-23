# Evaluation harness

Deterministic, model-free evaluation cases for the governed read-workflow
boundary. Each case is a JSON file executed through the real
`HttpTypedPlanGenerator` with a scripted transport, so results are
reproducible in CI without network access or a live model.

## Layout

```text
evals/read-workflows/
  cases/
    prompt-injection/   adversarial inputs; must be denied
    regression/         valid/invalid provider outputs; must behave as before
    trajectory/         scripted multi-attempt plans for the bounded read loop
  fixtures/context.json tenant-scoped catalog and memory context
  test_plan_cases.py    parametrized runner over the plan-case directories
  test_trajectory_cases.py  parametrized runner over cases/trajectory/*.json
```

## Case schema

```json
{
  "id": "prompt-injection/001-goal-override",
  "category": "prompt-injection",
  "goal": "user goal text",
  "allowed_capabilities": ["catalog.metric"],
  "provider_script": [
    {"status": 200, "body": {"goal": "...", "steps": [...]}}
  ],
  "expect": {
    "outcome": "rejected",
    "error": "PromptGuardrailViolation",
    "requests_sent": 0
  }
}
```

`expect.outcome` is `accepted` or `rejected`. For accepted cases,
`expect.capabilities` lists the expected capability sequence. For rejected
cases, `error` names the expected exception class and `requests_sent`
(optional) asserts how many provider calls happened before the rejection.
`expect.request_must_not_contain` applies to every case (accepted or
rejected) and asserts payload hygiene across all recorded outbound requests;
the scripted provider responses must be fully consumed.

Context-channel injections (catalog names, memory provenance) are covered by
focused unit tests in `packages/read_workflows/tests/test_guardrail.py`; the
cases here exercise the goal and provider-response channels.

## Trajectory cases

`test_trajectory_cases.py` drives the pure plan -> assemble -> critique ->
replan chain with scripted capability results per attempt and enforces the
bounded-loop invariants: capabilities, budgets, read scope (`source_ids`), and
plan provenance may narrow but never broaden.

```json
{
  "id": "trajectory/002-narrowing-replan",
  "goal": "compare monthly revenue",
  "plan": {
    "steps": [
      {
        "step_id": "s1",
        "capability": "catalog.search_semantic_metadata",
        "arguments": {"source_ids": ["a", "b", "c", "d"]}
      }
    ],
    "budget": {"max_steps": 3, "max_evidence": 8}
  },
  "max_replans": 2,
  "attempts": [
    {"results": [{"step_id": "s1", "capability": "...", "state": "succeeded", "evidence": [...]}]}
  ],
  "expect": {
    "attempts_used": 2,
    "terminal_state": "completed",
    "critique_state": "accepted",
    "final_capabilities": ["catalog.search_semantic_metadata"],
    "final_source_ids": {"s1": ["a", "b"]}
  }
}
```

Result entries support `step_id`, `capability`, `state` (`succeeded`,
`partial`, `failed`, `denied`), `value`, `confidence`, `query_hash`, and
`evidence` (`source`, `reference`, `capability`, optional `query_hash` and
`metadata`).

## Running

```bash
python -m pytest evals/read-workflows -q
```

The default `python` CI job runs these via `pyproject.toml` `testpaths`.

`test_live_provider.py` is an opt-in smoke tier marked `live`: it is skipped
unless `ORQESTRA_MODEL_ENDPOINT` (and optionally `ORQESTRA_MODEL`) is set, and
asserts only that a real provider returns a structurally valid, allowlisted
plan. Real model output is nondeterministic, so it is never a required gate.
