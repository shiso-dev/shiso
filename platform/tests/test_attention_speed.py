"""Attention answers as before and costs no more for more rows.

`attention_answers.json` is the whole answer for three people, made on the code before the speed
work, with times and ids taken out."""

import json
import re
from calendar import month_name
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.accounts.authority import AuthorityContext
from base.accounts.models import Grant, PersonCapability, Role, User
from base.tenancy.models import Environment, Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_user
from base.view_engine import access
from discovery.models import DriftProposal, Resource
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.operations.models import Operation
from fleet.operations.read_api import OperationSerializer
from fleet.tests.agents_helpers import make_host
from monitoring.tests.alerts_helpers import make_incident
from tests.test_attention_counts_once import every_kind as every_kind  # noqa: F401
from tests.test_attention_counts_once import foreign_backup, operation, shared, silent
from tests.test_attention_counts_once import people as people  # noqa: F401

pytestmark = pytest.mark.django_db
STORED = Path(__file__).with_name("attention_answers.json")
MONTHS = "|".join(month_name[1:])
PEOPLE = ("administrator", "person of A", "may not acknowledge")


def person(people: dict[str, User], who: str, client: Any) -> User:
    if who != "may not acknowledge":
        return people[who]
    user = make_user("viewer-only")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=client)
    PersonCapability.objects.create(user=user, capability="receive_alerts", level="none")
    return user


def answer(user: User) -> dict[str, Any]:
    response = api_as(user).get("/api/v1/attention?ordering=urgency&page_size=100")
    assert response.status_code == 200, response.content
    found: dict[str, Any] = response.json()
    return found


def without_times_and_ids(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {k: without_times_and_ids(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [without_times_and_ids(v) for v in value]
    if key == "requested_by" and re.fullmatch(r"o[0-9a-f]{8}", value or ""):
        return "N"  # the made operation's own person has a random name
    if key == "client" and value is not None:
        return "N"
    if not isinstance(value, str):
        return value
    if key == "id" and value.isdigit() or key == "id" and re.fullmatch(r"[0-9a-f-]{36}", value):
        return "N"
    value = re.sub(rf"\d{{1,2}} ({MONTHS}) \d{{4}}", "D", value)
    value = re.sub(r"\d{4}-\d\d-\d\d([T ][\d:.]+(Z|\+\d\d:\d\d)?)?", "T", value)
    value = re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", "N", value)
    value = re.sub(r"host-[0-9a-f]{6}", "host-X", value)
    return re.sub(r"([/=])\d+", r"\1N", value)


@pytest.mark.parametrize("who", PEOPLE)
def test_the_answer_is_the_answer_of_the_old_code(every_kind, people, who):
    found = without_times_and_ids(answer(person(people, who, every_kind.a)))
    assert found == json.loads(STORED.read_text())[who]


@pytest.mark.parametrize("who", ["person of A", "may not acknowledge"])
def test_a_person_of_one_client_reads_no_name_of_another(every_kind, people, who):
    shown = json.dumps(answer(person(people, who, every_kind.a))["results"])
    assert "A1-stg" in shown
    assert "B1-" not in shown


def test_the_title_of_an_operation_names_only_what_the_person_may_see(world, people):  # noqa: F811
    mine, other = world.envs["A1-stg"], world.envs["B1-stg"]
    made = operation("failed", mine)
    # the plan names both; only the row of one makes it visible
    targets = [{"type": "environment", "id": env.pk} for env in (mine, other)]
    Operation.objects.filter(pk=made.pk).update(targets=targets)
    for who, seen in (("person of A", ["A1-stg"]), ("administrator", ["A1-stg", "B1-stg"])):
        rows = answer(people[who])["results"]
        [shown] = [json.dumps(row) for row in rows if str(made.pk) in json.dumps(row)]
        assert [name for name in ("A1-stg", "B1-stg") if name in shown] == seen
        listed = api_as(people[who]).get(f"/api/v1/models/operations.operation/{made.pk}").json()
        assert listed["title"] in shown


# --- the rows the record rules give ---------------------------------------------------------------


def every_rule(model: str, ctx: AuthorityContext) -> set[Any]:
    """The rows by all rules of the person's groups, built one by one: the old reading."""
    built = access.load()
    found: set[Any] = set()
    for rule in built.rules[model]:
        assert rule.groups
        if any(access.who_passes(*group, ctx) for group in rule.groups):
            rows = apps.get_model(model)._default_manager.filter(access.rule_q(rule, ctx))
            found |= set(rows.values_list("pk", flat=True))
    return found


@pytest.mark.parametrize("who", PEOPLE)
def test_the_rows_of_every_rule_and_of_scoped_are_the_same(every_kind, people, who):
    ctx = AuthorityContext.for_user(person(people, who, every_kind.a))
    for model in ("discovery.Resource", "discovery.DriftProposal", "discovery.Relation"):
        found = set(access.load().scoped(model, ctx).values_list("pk", flat=True))
        assert found == every_rule(model, ctx), model


def test_no_other_group_rule_is_built_for_who_sees_every_row(every_kind, people, monkeypatch):
    built: list[str] = []
    real = access.rule_q

    def spy(rule: Any, ctx: Any) -> Any:
        if rule.groups and rule.domain != [[1, "=", 1]]:
            built.append(rule.id)
        return real(rule, ctx)

    monkeypatch.setattr(access, "rule_q", spy)
    ctx = AuthorityContext.for_user(people["administrator"])
    access.load().scoped("discovery.Resource", ctx)
    assert built == []


# --- what it costs --------------------------------------------------------------------------------


def one_more_of_each(n: int, world: Any) -> None:
    a1, stg, b_stg = world.envs["A1-stg"], world.envs["A1-prod"], world.envs["B1-stg"]
    operation("failed", a1)
    operation("waiting_for_approval", a1, b_stg)
    shared(f"runtime-{n}", "needs_separation", a1, b_stg)
    server = shared(f"postgres-{n}", "same_project_not_approved", a1, stg)
    Resource.objects.filter(pk=server.pk).update(kind="postgres_server")
    stale = seed_resource(make_host(), f"proposal-{n}", a1)
    DriftProposal.objects.create(resource=stale, changes={})
    loose = seed_resource(make_host(), f"loose-{n}")
    Resource.objects.filter(pk=loose.pk).update(kind="database")
    project = Project.objects.create(client=a1.client, name=f"P{n}")
    new = Environment.objects.create(
        project=project, client=a1.client, name=f"E{n}", kind="staging"
    )
    make_incident(environment=new)
    foreign_backup(a1)
    silent(project)


@pytest.mark.parametrize("who", ["administrator", "person of A"])
def test_more_rows_cost_no_more_queries_and_no_more_work(world, people, monkeypatch, who):  # noqa: F811
    serialized: list[Any] = []
    real = OperationSerializer.to_representation

    def spy(self: Any, instance: Any) -> Any:
        serialized.append(instance)
        return real(self, instance)

    monkeypatch.setattr(OperationSerializer, "to_representation", spy)
    user = people[who]
    queries, rows = [], []
    made = 0
    for total in (10, 60):
        while made < total:
            one_more_of_each(made, world)
            made += 1
        answer(user)  # the settings are read once for many requests
        with CaptureQueriesContext(connection) as captured:
            rows.append(answer(user)["count"])
        queries.append(len(captured))
    print(f"{who}: rows {rows}, queries {queries}, operations serialized {len(serialized)}")
    assert rows[1] > rows[0]
    assert queries[0] == queries[1]
    assert serialized == []
