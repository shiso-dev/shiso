"""MOD0 part 3b: V1 ships no old per-model API path (decision 0156); saved filters are generic.

Written before the removal (`.tmp/mod0/3b-failing-first.txt`).
"""

import dataclasses
import json
import re
from collections.abc import Iterator
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.urls import URLPattern, URLResolver, get_resolver

from base.tests.invitations_grants_helpers import api_as, make_admin
from base.view_engine.model_api import generic_routes

# The same list the web guard holds (web/src/api/generic-routes.test.ts), plus saved filters.
OLD_PREFIXES = [
    "clients",
    "projects",
    "environments",
    "operations",
    "hosts",
    "resources",
    "scans",
    "discovery",
    "relations",
    "proposals",
    "users",
    "grants",
    "invitations",
    "role-settings",
    "service-accounts",
    "saved-filters",
]
OLD = re.compile(rf"^\^?api/v1/({'|'.join(OLD_PREFIXES)})(?![\w-])")
SPECIAL_AUDIT = "api/v1/operations/<uuid:pk>/audit-events"
SAVED = "/api/v1/models/accounts.savedfilter/"


def patterns(items: list[Any], prefix: str = "") -> Iterator[str]:
    for p in items:
        if isinstance(p, URLResolver):
            yield from patterns(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern):
            yield prefix + str(p.pattern)


def test_a_the_resolver_has_no_route_under_an_old_model_prefix():
    found = [p for p in patterns(get_resolver().url_patterns) if OLD.match(p)]
    assert found == [SPECIAL_AUDIT]  # the one special route that stays (0154, point 6)


@pytest.mark.django_db
def test_b_openapi_lists_no_old_model_path():
    out = StringIO()
    call_command("spectacular", format="openapi-json", stdout=out)
    paths = json.loads(out.getvalue())["paths"]
    old = [p for p in paths if OLD.match(p.lstrip("/"))]
    assert old == ["/api/v1/operations/{id}/audit-events"]
    assert SAVED in paths


@pytest.mark.django_db
def test_c_saved_filters_are_generic_and_per_person():
    ana, bea = make_admin("sf-ana"), make_admin("sf-bea")
    mine = api_as(ana).post(
        SAVED, {"name": "mine", "model": "tenancy.Client", "presets": []}, format="json"
    )
    assert mine.status_code == 201, mine.content
    listed = api_as(bea).get(SAVED, {"model": "tenancy.Client"})
    assert listed.status_code == 200 and listed.json()["results"] == []
    assert api_as(bea).get(f"{SAVED}{mine.json()['id']}").status_code == 404
    assert api_as(bea).delete(f"{SAVED}{mine.json()['id']}").status_code == 404
    assert api_as(ana).get(SAVED, {"model": "tenancy.Client"}).json()["count"] == 1


@pytest.mark.django_db
def test_c_the_model_query_is_required_to_list():
    assert api_as(make_admin("sf-q")).get(SAVED).status_code == 404


def test_d_no_declared_action_ignores_extra_fields():
    from base.view_engine.model_api import ModelAction

    assert "ignore_extra" not in {f.name for f in dataclasses.fields(ModelAction)}
    for route in generic_routes():
        for action in route.callback.cls.api.actions:  # type: ignore[attr-defined]
            assert not getattr(action, "ignore_extra", False), action.key
