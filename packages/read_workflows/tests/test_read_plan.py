from __future__ import annotations

import pytest

from read_workflows.read_plan import (
    MAX_LIMIT,
    ReadPlanError,
    TypedReadPlan,
    compile_read_plan,
)


def test_compiles_a_quoted_bounded_select():
    plan = TypedReadPlan(
        source_id="warehouse",
        table="orders",
        columns=("order_id", "amount"),
        limit=25,
    )

    compiled = compile_read_plan(plan)

    assert compiled.sql == 'SELECT "order_id", "amount" FROM "orders" LIMIT 25'
    assert compiled.params == {}


@pytest.mark.parametrize(
    "table,columns",
    [
        ("orders; DROP TABLE users", ("amount",)),
        ("orders", ("amount) FROM secrets --",)),
        ("orders", ("amount", "amount")),
        ("orders", ()),
        ("", ("amount",)),
    ],
)
def test_rejects_unsafe_or_empty_identifiers(table, columns):
    with pytest.raises(ReadPlanError):
        TypedReadPlan(source_id="warehouse", table=table, columns=columns)


@pytest.mark.parametrize("limit", [0, -1, MAX_LIMIT + 1, True, 1.5, "10"])
def test_rejects_out_of_range_limits(limit):
    with pytest.raises(ReadPlanError):
        TypedReadPlan(
            source_id="warehouse",
            table="orders",
            columns=("amount",),
            limit=limit,
        )


def test_rechecks_the_plan_type_before_compiling():
    with pytest.raises(ReadPlanError):
        compile_read_plan("SELECT 1")  # type: ignore[arg-type]
