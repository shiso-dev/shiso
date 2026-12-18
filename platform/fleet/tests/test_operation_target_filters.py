"""Related counts and lists share one scoped filter, even for mixed-client operations."""

from typing import Any

import pytest

from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.model_urls import model_url
from base.tests.permission_surface_helpers import principal
from fleet.operations import services
from fleet.operations.models import Operation, OperationTarget

pytestmark = pytest.mark.django_db


def create(admin: Any, targets: list[dict[str, Any]], key: str) -> Operation:
    return services.create_operation(
        admin,
        action_type="noop.echo",
        action_version=1,
        targets=targets,
        arguments={"message": "filter"},
        idempotency_key=key,
    )[0]


@pytest.mark.parametrize(
    "kind, attribute", [("environment", "envs"), ("project", "a1"), ("client", "a")]
)
def test_target_filters_narrow_after_whole_operation_scope(world, kind, attribute):
    admin = make_admin("target-filter-admin")
    own = world.envs["A1-stg"] if attribute == "envs" else getattr(world, attribute)
    other = {"environment": world.envs["B1-prod"], "project": world.b1, "client": world.b}[kind]
    target = {"type": kind, "id": own.pk}
    mine = create(admin, [target], "own")
    hidden = create(admin, [target, {"type": kind, "id": other.pk}], "mixed")
    create(admin, [{"type": kind, "id": other.pk}], "other")
    api = api_as(principal(world, "developer"))
    rows = api.get("/api/v1/models/operations.operation/", {kind: own.pk}).json()
    assert rows["count"] == len(rows["results"]) == 1
    assert [row["id"] for row in rows["results"]] == [str(mine.pk)]
    assert str(hidden.pk) not in str(rows)
    assert api.get("/api/v1/models/operations.operation/", {kind: other.pk}).json()["count"] == 0
    assert api.get("/api/v1/models/operations.operation/", {kind: "not-an-id"}).status_code == 400
    admin_rows = api_as(admin).get("/api/v1/models/operations.operation/", {kind: own.pk}).json()
    assert admin_rows["count"] == 2
    assert {row["id"] for row in admin_rows["results"]} == {str(mine.pk), str(hidden.pk)}


def test_the_operations_tab_list_is_the_target_list_for_each_role(world):
    admin = make_admin("target-count-admin")
    target = {"type": "environment", "id": world.envs["A1-stg"].pk}
    create(admin, [target], "count-own")
    create(admin, [target, {"type": "environment", "id": world.envs["B1-prod"].pk}], "count-mixed")
    for user, expected in ((admin, 2), (principal(world, "developer"), 1), (principal(world), 1)):
        api = api_as(user)
        # the Operations tab of the environment asks for exactly this list
        form = api.get("/api/v1/views/tenancy.Environment").json()["form"]
        (tab,) = [n for n in form["children"] if n["key"] == "operations"]
        (field,) = tab["children"]
        assert field["route"] == "/operations"
        data = api.get(
            model_url(field["route"].lstrip("/")), {field["target_filter"]: world.envs["A1-stg"].pk}
        ).json()
        assert data["count"] == len(data["results"]) == expected


def test_repeated_target_index_rows_do_not_duplicate_operations(world):
    # Defence for indexed input imported by tooling, not only the ordinary write validator.
    admin = make_admin("target-repeat-admin")
    env = world.envs["A1-stg"]
    operation = create(admin, [{"type": "environment", "id": env.pk}], "duplicate")
    OperationTarget.objects.create(operation=operation, target_environment=env, client=env.client)
    data = api_as(admin).get("/api/v1/models/operations.operation/", {"environment": env.pk}).json()
    assert data["count"] == len(data["results"]) == 1
