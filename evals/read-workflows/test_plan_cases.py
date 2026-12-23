from __future__ import annotations

import json
from pathlib import Path

import pytest

from execution_kernel import Principal
from memory_service import (
    MemoryClassification,
    MemoryProvenance,
    MemoryRecord,
    MemoryRetention,
    MemoryScope,
    RetentionClass,
)
from read_workflows import (
    GovernedContext,
    HttpTypedPlanGenerator,
    ModelProviderResponseError,
    PromptGuardrailViolation,
)
from semantic_catalog import (
    Classification,
    ColumnMetadata,
    DataSourceMetadata,
    SourceKind,
    TableMetadata,
)

CASES_ROOT = Path(__file__).parent / "cases"
PLAN_CASE_DIRECTORIES = ("prompt-injection", "regression")
CASES = sorted(
    path
    for directory in PLAN_CASE_DIRECTORIES
    for path in (CASES_ROOT / directory).rglob("*.json")
)

ERRORS = {
    "PromptGuardrailViolation": PromptGuardrailViolation,
    "ModelProviderResponseError": ModelProviderResponseError,
}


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


def _context() -> GovernedContext:
    data = json.loads((Path(__file__).parent / "fixtures" / "context.json").read_text())
    tenant = data["tenant_id"]
    catalog = tuple(
        DataSourceMetadata(
            tenant_id=tenant,
            source_id=source["source_id"],
            name=source["name"],
            kind=SourceKind[source["kind"].upper()],
            classification=Classification[source["classification"].upper()],
            tables=tuple(
                TableMetadata(
                    tenant_id=tenant,
                    source_id=source["source_id"],
                    table_id=table["table_id"],
                    name=table["name"],
                    columns=tuple(
                        ColumnMetadata(
                            tenant_id=tenant,
                            source_id=source["source_id"],
                            table_id=table["table_id"],
                            name=column["name"],
                            data_type=column["data_type"],
                        )
                        for column in table["columns"]
                    ),
                )
                for table in source["tables"]
            ),
        )
        for source in data["catalog"]
    )
    memories = tuple(
        MemoryRecord(
            org_id=tenant,
            scope=MemoryScope.TENANT,
            scope_id=tenant,
            content=memory["content"],
            classification=MemoryClassification[memory["classification"].upper()],
            retention=MemoryRetention(RetentionClass.STANDARD),
            provenance=MemoryProvenance(
                memory["source"], memory["source_id"], "user-1", "verified"
            ),
        )
        for memory in data["memories"]
    )
    return GovernedContext(tenant_id=tenant, catalog=catalog, memories=memories)


@pytest.mark.parametrize(
    "case_path", CASES, ids=[str(p.relative_to(CASES_ROOT)) for p in CASES]
)
def test_plan_case(case_path: Path) -> None:
    case = json.loads(case_path.read_text())
    transport = _Transport(
        [
            (item["status"], json.dumps(item["body"]).encode())
            for item in case.get("provider_script", [])
        ]
    )
    generator = HttpTypedPlanGenerator(
        endpoint="https://model.example.test/v1/plan",
        model="model-v1",
        prompt_version="prompt-v1",
        allowed_capabilities=frozenset(
            case.get("allowed_capabilities", ["catalog.metric"])
        ),
        transport=transport,
    )
    expect = case["expect"]
    principal = Principal(user_id="user-1", org_id="org-1")

    if expect["outcome"] == "accepted":
        plan = generator.generate(principal, case["goal"], _context())
        assert [step.capability for step in plan.steps] == expect["capabilities"]
    else:
        with pytest.raises(ERRORS[expect["error"]]):
            generator.generate(principal, case["goal"], _context())
        if "requests_sent" in expect:
            assert len(transport.requests) == expect["requests_sent"]
    sent = "\n".join(json.dumps(request[2]) for request in transport.requests)
    for forbidden in expect.get("request_must_not_contain", []):
        assert forbidden not in sent, f"request leaked {forbidden!r}"
    assert transport.responses == [], "provider script was not fully consumed"
