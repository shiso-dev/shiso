"""The Operations tab of a resource and of a project. Operations name no resource as a target: the
newest plan says which service or database each step is for. The tab shows exactly those, and of
them the ones this person may open."""

from typing import Any

import pytest

from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.model_urls import model_url
from base.tests.permission_surface_helpers import principal
from discovery.models import Resource
from fleet.operations import services
from fleet.operations.models import Operation
from workflows.tests.service_control_helpers import host, make_runtime, verb_op

pytestmark = pytest.mark.django_db
LIST = model_url("operations")


def shown(user: Any, **filters: Any) -> list[str]:
    r = api_as(user).get(LIST, filters)
    assert r.status_code == 200, r.content
    rows = r.json()
    assert rows["count"] == len(rows["results"])
    return [row["id"] for row in rows["results"]]


def environment(env: Any) -> list[dict[str, Any]]:
    return [{"type": "environment", "id": env.pk}]


def echo(user: Any, targets: list[dict[str, Any]], key: str) -> Operation:
    return services.create_operation(
        user, action_type="noop.echo", action_version=1, targets=targets,
        arguments={"message": "x"}, idempotency_key=key,
    )[0]  # fmt: skip


@pytest.fixture
def admin() -> Any:
    return make_admin("tab-admin")


@pytest.fixture
def two(world) -> Any:
    """Two Odoo services on one server: of client A and of client B."""
    server = host()
    a, b = world.envs["A1-stg"], world.envs["B1-stg"]
    return make_runtime(server, "a.service", [a]), make_runtime(server, "b.service", [b])


# ---------------------------------------------------------------------------------- a resource
def test_a_service_shows_what_was_done_to_it_and_not_to_its_neighbour(world, admin, two):
    a, b = two
    first = verb_op(admin, "restart", environment(world.envs["A1-stg"]), key="1")
    second = verb_op(admin, "restart", environment(world.envs["B1-stg"]), key="2")
    server = [{"type": "host", "id": a.host_id}]
    third = verb_op(admin, "stop", server, {"unit": "a.service"}, key="3")
    services.create_operation(
        admin, action_type="host.discover", action_version=1, targets=server, arguments={},
        idempotency_key="4",
    )  # fmt: skip
    assert shown(admin, resource=a.pk) == [str(third.pk), str(first.pk)]
    assert shown(admin, resource=b.pk) == [str(second.pk)]


def test_the_history_stays_when_the_service_is_not_found_any_more(world, admin, two):
    a, _ = two
    done = verb_op(admin, "restart", environment(world.envs["A1-stg"]))
    Resource.objects.filter(pk=a.pk).update(state="gone", status={"missing": True})
    assert shown(admin, resource=a.pk) == [str(done.pk)]


def test_a_service_of_the_same_name_on_another_server_is_another_one(world, admin, two):
    verb_op(admin, "restart", environment(world.envs["A1-stg"]))
    other = make_runtime(host(), "a.service", [world.envs["A1-prod"]])
    assert shown(admin, resource=other.pk) == []


def test_a_person_gets_only_operations_they_may_open(world, admin, two):
    a, b = two
    mine = verb_op(admin, "restart", environment(world.envs["A1-stg"]), key="1")
    verb_op(admin, "restart", environment(world.envs["B1-stg"]), key="2")
    verb_op(admin, "stop", [{"type": "host", "id": a.host_id}], {"unit": "a.service"}, key="3")
    developer = principal(world, "developer")
    assert shown(developer, resource=a.pk) == [str(mine.pk)]  # one on the server is not theirs


def test_a_resource_one_may_not_open_answers_like_one_that_does_not_exist(world, admin, two):
    """The person may open the operation, but the service serves somebody else by now."""
    a, _ = two
    verb_op(admin, "restart", environment(world.envs["A1-stg"]))
    developer = principal(world, "developer")
    Resource.objects.filter(kind="database").update(environment=world.envs["B1-stg"])
    assert shown(developer, resource=a.pk) == shown(developer, resource=987654) == []
    assert len(shown(developer, environment=world.envs["A1-stg"].pk)) == 1


@pytest.mark.parametrize("kind", ["postgres_server", "database"])
def test_a_resource_that_no_plan_names_shows_none(world, admin, two, kind):
    verb_op(admin, "restart", environment(world.envs["A1-stg"]))
    found = Resource.objects.filter(kind=kind)[0]
    assert shown(admin, resource=found.pk) == []


def test_only_the_newest_plan_counts(world, admin, two):
    a, b = two
    done = verb_op(admin, "restart", environment(world.envs["A1-stg"]))
    first = done.plan_revisions.get()
    step = {**first.content["effects"][0], "resource": f"service:{b.host_id}.b.service"}
    done.plan_revisions.create(
        number=2, digest="0" * 64, content={**first.content, "effects": [step]}
    )
    assert shown(admin, resource=a.pk) == []
    assert shown(admin, resource=b.pk) == [str(done.pk)]


def test_what_is_no_id_is_refused(admin):
    for name in ("resource", "within_project"):
        assert api_as(admin).get(LIST, {name: "x"}).status_code == 400
        assert shown(admin, **{name: 2**70}) == []


# ----------------------------------------------------------------------------------- a project
def test_a_project_shows_the_operations_of_all_its_environments(world, admin):
    stg, prod = world.envs["A1-stg"], world.envs["A1-prod"]
    one = echo(admin, environment(stg), "1")
    both = echo(admin, [*environment(stg), *environment(prod)], "2")
    itself = echo(admin, [{"type": "project", "id": world.a1.pk}], "3")
    mixed = echo(admin, [*environment(stg), *environment(world.envs["B1-stg"])], "4")
    echo(admin, environment(world.envs["B1-stg"]), "5")
    newest_first = [str(o.pk) for o in (mixed, itself, both, one)]
    assert shown(admin, within_project=world.a1.pk) == newest_first
    developer = principal(world, "developer")
    seen = set(shown(developer, within_project=world.a1.pk))
    assert str(one.pk) in seen and str(mixed.pk) not in seen
    assert seen <= set(shown(developer))
    assert shown(developer, within_project=world.b1.pk) == []


@pytest.mark.parametrize(
    "model, name", [("discovery.Resource", "resource"), ("tenancy.Project", "within_project")]
)
def test_the_tab_asks_for_exactly_this_list(admin, model, name):
    form = api_as(admin).get(f"/api/v1/views/{model}").json()["form"]
    (tab,) = [n for n in form["children"] if n["key"] == "operations"]
    (field,) = tab["children"]
    assert (field["widget"], field["route"]) == ("related_records", "/operations")
    assert field["target_filter"] == name


def test_the_export_of_the_filtered_list_is_filtered_too(world, admin, two):
    verb_op(admin, "restart", environment(world.envs["A1-stg"]))

    def lines(resource: Resource) -> int:
        answer: Any = api_as(admin).get(
            "/api/v1/exports/operations.Operation", {"resource": resource.pk}
        )
        return b"".join(answer.streaming_content).count(b"\n")

    rows = [lines(r) for r in two]
    assert rows == [2, 1]  # the heading, and the one operation of client A's service
