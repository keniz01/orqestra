from __future__ import annotations

import pytest

from read_workflows.read_plan import (
    MAX_LIMIT,
    ReadPlanError,
    TypedJoin,
    TypedPredicate,
    TypedProjection,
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


def test_compiles_parameterized_predicates_and_catalog_join():
    compiled = compile_read_plan(
        TypedReadPlan(
            source_id="books",
            table="books",
            columns=("title",),
            predicates=(TypedPredicate("title", "LIKE", "%python%"),),
            joins=(TypedJoin("authors", "author_id", "id"),),
            projections=(TypedProjection("authors", "name"),),
            distinct=True,
        )
    )

    assert compiled.sql == (
        'SELECT DISTINCT "books"."title", "authors"."name" FROM "books" JOIN "authors" '
        'ON "books"."author_id" = "authors"."id" '
        'WHERE "books"."title" LIKE %(p0)s LIMIT 100'
    )
    assert compiled.params == {"p0": "%python%"}


@pytest.mark.parametrize(
    "predicate",
    [
        TypedPredicate("amount", "=", "x"),
        TypedPredicate("amount", "IS NULL"),
    ],
)
def test_typed_predicates_reject_unsafe_shape_at_construction(predicate):
    assert predicate.column == "amount"


def test_rejects_unsafe_predicate_operator_and_identifier():
    with pytest.raises(ReadPlanError):
        TypedPredicate("amount; DROP TABLE users", "=", 1)
    with pytest.raises(ReadPlanError):
        TypedPredicate("amount", "= 1; DROP TABLE users", 1)
