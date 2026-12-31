"""U3a list contract, visibility and bounded query regression checks for every endpoint."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.accounts.authority import AuthorityContext
from base.accounts.models import Grant, Role
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.list_endpoints_helpers import endpoint, rows
from discovery.host_clients import with_client_summary
from discovery.models import Resource
from fleet.tests.agents_helpers import make_host

from .discovery_access_helpers import seed_resource
from .list_endpoints_helpers import CASES, seed_page
from .m02_world import world as world

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("case", CASES)
def test_every_list_contract(world, case, django_assert_num_queries):
    view, _ = CASES[case]
    qs = seed_page(case, world)
    if case == "environments":
        # Status, the marks and the versions read a server's agents and the visible services only
        # when the page has a server: the page of one row below needs one, as the page of 100 has.
        seed_resource(make_host(), "one-row", qs.order_by(*view.ordering, "pk").first())
    if case == "hosts":  # its client filter is an annotation of the scoped list query
        qs = with_client_summary(qs, AuthorityContext.for_user(world.admin))
    api, url = api_as(world.admin), endpoint(case, world)
    baseline = rows(api, url, {"page_size": 100})
    assert len(baseline["results"]) == 100
    assert baseline["count"] == qs.count()
    key = "key" if case == "roles" else "id"
    expected = qs.order_by(*view.ordering).values_list(key, flat=True)[:100]
    assert [str(r[key]) for r in baseline["results"]] == [str(pk) for pk in expected]
    for field in view.ordering_fields:
        for prefix in ("", "-"):
            order = prefix + field
            result = rows(api, url, {"ordering": order, "page_size": 100})
            expected = qs.order_by(order, "pk").values_list(key, flat=True)[:100]
            assert [str(r[key]) for r in result["results"]] == [str(pk) for pk in expected]
    for parameter, lookup in getattr(view, "filter_params", {}).items():
        value = qs.exclude(**{lookup: None}).values_list(lookup, flat=True).first()
        if value is not None:
            result = rows(api, url, {parameter: value, "page_size": 100})
            assert result["count"] == qs.filter(**{lookup: value}).count()
        response = api.get(url, {parameter: "invalid"})
        assert response.status_code == 400 and parameter in response.json()
    for parameter, lookup in getattr(view, "filter_text", {}).items():
        value = qs.values_list(lookup, flat=True).first()
        assert rows(api, url, {parameter: value})["count"] == qs.filter(**{lookup: value}).count()
        if qs.model._meta.get_field(lookup).choices:
            response = api.get(url, {parameter: "invalid"})
            assert response.status_code == 400 and parameter in response.json()
    field = view.search_fields[0]
    if field in getattr(view, "search_words", {}):  # no column: a word the list shows in it
        value = baseline["results"][0][field].split()[0]
    else:
        value = qs.values_list(field, flat=True).first()
    assert rows(api, url, {"search": str(value)})["count"] > 0
    assert rows(api, url, {"search": "NO-SUCH-NEEDLE"})["count"] == 0
    for parameter, value in (("ordering", "hidden"), ("page_size", 101), ("cursor", "!!!")):
        response = api.get(url, {parameter: value})
        assert response.status_code == 400 and parameter in response.json()
    # Assert the concrete endpoint budget, including auth/authority and its serializer.
    with CaptureQueriesContext(connection) as captured:
        rows(api, url, {"page_size": 1})
    with django_assert_num_queries(len(captured)):
        rows(api, url, {"page_size": 100})


@pytest.mark.parametrize("role", ["developer", "functional_consultant"])
def test_scoped_lists_and_hidden_runtime_values(world, role):
    user = make_user(f"scope-{role}")
    Grant.objects.create(user=user, role=Role.objects.get(key=role), client_id=world.a.client["id"])
    api = api_as(user)
    runtime = Resource.objects.get(pk=world.a.resource_id)
    runtime.attributes = {"db_name": "HIDDEN-ZZBRAVO", "dbfilter": "SECRET-SELECTOR"}
    runtime.derived = {"databases": ["HIDDEN-ZZBRAVO"], "scope": []}
    runtime.save()
    for kind in (
        "clients",
        "projects",
        "environments",
        "resources",
        "relations",
        "proposals",
        "operations",
    ):
        url = endpoint(kind, world)
        baseline = rows(api, url)
        assert world.marker not in str(baseline)
        assert rows(api, url, {"search": world.marker})["count"] == 0
        assert rows(api, url, {"search": "HIDDEN-ZZBRAVO"})["count"] == 0
        assert rows(api, url, {"db_name": "HIDDEN-ZZBRAVO"}) == baseline
    baseline = rows(api, "/api/v1/models/discovery.resource/")
    assert runtime.pk in [r["id"] for r in baseline["results"]]
    assert baseline["count"] == 2
    for value in ("attributes__db_name", "derived__databases"):
        for marker in ("HIDDEN-ZZBRAVO", "does-not-exist"):
            filtered = rows(api, "/api/v1/models/discovery.resource/", {value: marker})
            assert filtered["count"] == baseline["count"]
            assert filtered["results"] == baseline["results"]
        response = api.get("/api/v1/models/discovery.resource/", {"ordering": value})
        assert response.status_code == 400 and "ordering" in response.json()
    assert (
        rows(
            api,
            "/api/v1/models/discovery.resource/",
            {"environment": world.b.envs["staging"]["id"]},
        )["count"]
        == 0
    )
    for kind in ("hosts", "scans", "grants", "service-accounts"):
        assert api.get(endpoint(kind, world)).status_code == 403
