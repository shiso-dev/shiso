"""The name of an operation has no full stop, in lists, links and Attention."""

import pytest

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.operations_helpers import env_target
from fleet.operations import decisions
from fleet.operations.models import Operation

from .operations_helpers import create, set_state

pytestmark = pytest.mark.django_db


def test_the_name_in_lists_has_no_full_stop(world):  # noqa: F811
    admin = make_admin()
    operation = create(admin, [env_target(world.envs["A1-stg"])], "named")
    found = api_as(admin).get(f"/api/v1/models/operations.operation/{operation.pk}").json()
    assert found["summary"] == found["title"]
    assert not found["summary"].endswith(".")


def test_attention_names_it_without_a_full_stop(world):  # noqa: F811
    admin = make_admin()
    operation = create(admin, [env_target(world.envs["A1-stg"])], "failed")
    set_state(Operation.objects.filter(pk=operation.pk), "failed")
    rows = api_as(admin).get("/api/v1/attention").json()["results"]
    (label,) = [row["label"] for row in rows if row["id"] == str(operation.pk)]
    assert not label.endswith(".")


def test_a_rejected_one_parts_the_name_from_its_reason(world):  # noqa: F811
    admin = make_admin()
    operation = create(admin, [env_target(world.envs["A1-prod"])], "rejected")
    decisions.reject(admin, operation, "Not now.")
    rows = api_as(admin).get("/api/v1/attention").json()["results"]
    (row,) = [row for row in rows if row["id"] == str(operation.pk)]
    assert not row["label"].endswith(".") and row["detail"] == "Reason: Not now."


def test_search_names_it_as_everywhere(world):  # noqa: F811
    admin = make_admin()
    operation = create(admin, [env_target(world.envs["A1-stg"])], "found")
    found = api_as(admin).get(f"/api/v1/models/operations.operation/{operation.pk}").json()
    hits = api_as(admin).get("/api/v1/search?q=environment").json()["results"]
    (label,) = [hit["label"] for hit in hits if hit["id"] == str(operation.pk)]
    assert label == found["title"]
