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
  fixtures/context.json tenant-scoped catalog and memory context
  test_plan_cases.py    parametrized runner over cases/**/*.json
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
`expect.capabilities` lists the expected capability sequence and
`expect.request_must_not_contain` asserts payload hygiene on the recorded
outbound request. For rejected cases, `error` names the expected exception
class and `requests_sent` (optional) asserts how many provider calls happened
before the rejection.

Context-channel injections (catalog names, memory provenance) are covered by
focused unit tests in `packages/read_workflows/tests/test_guardrail.py`; the
cases here exercise the goal and provider-response channels.

## Running

```bash
python -m pytest evals/read-workflows -q
```

The default `python` CI job runs these via `pyproject.toml` `testpaths`.

`test_live_provider.py` is an opt-in smoke tier marked `live`: it is skipped
unless `ORQESTRA_MODEL_ENDPOINT` (and optionally `ORQESTRA_MODEL`) is set, and
asserts only that a real provider returns a structurally valid, allowlisted
plan. Real model output is nondeterministic, so it is never a required gate.
