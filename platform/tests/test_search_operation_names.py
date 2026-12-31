"""The search names an operation with only what the person may see, and at one cost for one hit
or ten."""

from types import SimpleNamespace
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Client, Environment, Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.operations_helpers import env_target
from fleet.operations.models import Operation
from fleet.tests.operations_helpers import create

pytestmark = pytest.mark.django_db
MINE, THEIRS = "Cedar staging", "Borealis staging"
# "environment" stands in the stored targets, so it finds every operation of these tests
URL = "/api/v1/search?q=environment"


@pytest.fixture
def named(world: SimpleNamespace) -> SimpleNamespace:  # noqa: F811
    for model, row, name in (
        (Client, world.a, "Acme Trading"),
        (Client, world.b, "Borealis Foods"),
        (Project, world.a1, "Cedar project"),
        (Environment, world.envs["A1-stg"], MINE),
        (Environment, world.envs["B1-stg"], THEIRS),
    ):
        model.objects.filter(pk=row.pk).update(name=name)
    return world


def person(name: str, **scope: Any) -> User:
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), **scope)
    return user


def labels(user: User) -> list[str]:
    response = api_as(user).get(URL)
    assert response.status_code == 200, response.content
    return [hit["label"] for hit in response.json()["results"] if hit["kind"] == "operation"]


def test_who_may_not_see_every_target_gets_no_hit(named):
    admin = make_admin()
    create(admin, [env_target(named.envs["A1-stg"]), env_target(named.envs["B1-stg"])], "both")
    assert labels(person("one-client", client=named.a)) == []
    assert len(labels(admin)) == 1


def test_a_hit_names_no_client_or_project_above_what_the_person_may_see(named):
    create(make_admin(), [env_target(named.envs["A1-stg"])], "one")
    [label] = labels(person("one-environment", environment=named.envs["A1-stg"]))
    assert MINE in label
    assert "Acme" not in label and "Cedar project" not in label


def test_a_target_the_person_may_not_see_is_not_named(named):
    """The record rules show no such operation through normal work. Should the stored targets ever
    say more than the rows the rules read, the name still holds back, as the list's does."""
    admin = make_admin()
    mine, theirs = named.envs["A1-stg"], named.envs["B1-stg"]
    operation = create(admin, [env_target(mine)], "stored")
    Operation.objects.filter(pk=operation.pk).update(targets=[env_target(mine), env_target(theirs)])
    user = person("one-client", client=named.a)
    [label] = labels(user)
    assert MINE in label and THEIRS not in label
    Project.objects.filter(pk=theirs.project_id).update(name="Borealis project")
    url = f"/api/v1/models/operations.operation/{operation.pk}"
    shown = api_as(user).get(url).json()
    assert label == shown["title"]
    assert shown["project_name"] == "Cedar project"
    assert api_as(admin).get(url).json()["project_name"] == "Borealis project, Cedar project"
    assert THEIRS in labels(admin)[0]


def test_ten_hits_cost_the_queries_of_one(named):
    admin = make_admin()
    api = api_as(admin)
    target = [env_target(named.envs["A1-stg"])]

    def asked() -> tuple[int, int]:
        with CaptureQueriesContext(connection) as queries:
            hits = api.get(URL).json()["results"]
        return sum(hit["kind"] == "operation" for hit in hits), len(queries)

    create(admin, target, "0")
    asked()  # what a first request builds once
    hits_one, one = asked()
    for number in range(1, 10):
        create(admin, target, str(number))
    hits_ten, ten = asked()
    assert (hits_one, hits_ten) == (1, 10)
    assert ten == one, (one, ten)
