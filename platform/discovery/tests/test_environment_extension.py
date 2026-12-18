"""An extension field shows in the model API by itself, read-only, and is not searchable.

`observation` is added to `tenancy.Environment` by discovery's `extensions.py`; the serializers
of `base` do not name it (decision 0163, points 3 and 5).
"""

import pytest

from base.tenancy.api import EnvironmentDetailSerializer, EnvironmentSerializer
from base.tests.m02_world import World
from discovery.tests.m02_world import world as world  # noqa: PLC0414

pytestmark = pytest.mark.django_db
LIST = "/api/v1/models/tenancy.environment/"


def test_core_serializers_do_not_declare_the_extension_field() -> None:
    for serializer in (EnvironmentSerializer, EnvironmentDetailSerializer):
        assert "observation" in serializer().fields  # added at start, with no edit here
        assert serializer().fields["observation"].read_only
    assert not hasattr(EnvironmentSerializer, "get_observation")


def test_list_and_detail_show_it_and_the_schema_names_it(world: World) -> None:
    api, env = world.admin_api, world.a.envs["staging"]["id"]
    rows = api.get(LIST).json()["results"]
    assert rows and all(set(row["observation"]) >= {"freshness"} for row in rows)
    assert api.get(f"{LIST}{env}").json()["observation"]["freshness"]


def test_it_cannot_be_written_sorted_or_filtered(world: World) -> None:
    api, env = world.admin_api, world.a.envs["staging"]["id"]
    refused = api.patch(f"{LIST}{env}", {"observation": {}}, format="json")
    assert refused.status_code == 400 and "observation" in refused.json()
    for param in ("ordering", "observation"):
        shown = api.get(LIST, {param: "observation"}).json()
        unknown = api.get(LIST, {param: "nonsense_field"}).json()
        assert shown == unknown  # as for any unknown sort or filter field


def test_the_list_computes_every_environment_at_once_and_queries_do_not_grow(world: World) -> None:
    """Test (b) on the real list: the extension field runs once for the page, so a larger page
    costs the same number of queries."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from base.tenancy.models import Environment

    api = world.admin_api

    def count() -> tuple[int, int]:
        with CaptureQueriesContext(connection) as queries:
            rows = api.get(LIST, {"page_size": 100}).json()["results"]
        return len(rows), len(queries)

    few_rows, few = count()
    seed = Environment.objects.get(pk=world.a.envs["staging"]["id"])
    for n in range(12):
        Environment.objects.create(
            project=seed.project, client=seed.client, name=f"extra-{n}", kind="development"
        )
    many_rows, many = count()
    assert many_rows == few_rows + 12 and many == few
