"""One shared fixture drives both interpreters; Q translation executes only trusted filters."""

import json
from pathlib import Path
from typing import Any

import pytest

from base.tenancy.models import Client
from base.view_engine.domains import evaluate, parse, to_q

CASES = json.loads(
    (Path(__file__).resolve().parents[3] / "docs/design/domain-cases.json").read_text()
)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
def test_shared_domains(case):
    if case.get("error"):
        with pytest.raises(ValueError):
            evaluate(case["domain"], case["record"])
    else:
        assert evaluate(case["domain"], case["record"]) is case["expected"]


def test_domain_complexity_and_lookup_allowlist():
    for domain in ([["id", "=", 1]] * 101, ["!"] * 32 + [["id", "=", 1]]):
        with pytest.raises(ValueError):
            parse(domain)
    with pytest.raises(ValueError, match="outside the list allowlist"):
        to_q([["password", "=", "guess"]], {"id": "id"})


@pytest.mark.django_db
def test_q_matches_evaluation_on_scoped_rows():
    a = Client.objects.create(name="A%_", slug="a")
    b = Client.objects.create(name="Beta", slug="b")
    Client.objects.create(name="Outside", slug="outside")
    scoped = Client.objects.filter(pk__in=[a.pk, b.pk])
    domains: list[list[Any]] = [
        [],
        [["name", "=", "Beta"]],
        [["name", "!=", "Beta"]],
        [["id", ">", a.pk]],
        [["id", ">=", b.pk]],
        [["id", "<", b.pk]],
        [["id", "<=", a.pk]],
        [["id", "in", [a.pk]]],
        [["id", "not in", [a.pk]]],
        [["id", "in", []]],
        [["name", "ilike", "%_"]],
        ["|", ["name", "=", "Outside"], ["name", "=", "Beta"]],
        ["!", ["name", "=", "Beta"]],
        ["&", ["id", ">=", a.pk], ["id", "<=", b.pk]],
    ]
    records = list(scoped.values("id", "name"))
    for domain in domains:
        expected = {record["id"] for record in records if evaluate(domain, dict(record))}
        assert (
            set(
                scoped.filter(to_q(domain, {"id": "id", "name": "name"})).values_list(
                    "id", flat=True
                )
            )
            == expected
        )


@pytest.mark.parametrize("token", ["x", 5, ["id", "="], ["id", "=", 1, 2], {"id": 1}])
def test_a_condition_must_be_field_operator_value(token):
    with pytest.raises(ValueError, match=r"Expected \[field, operator, value\]"):
        parse([token])
