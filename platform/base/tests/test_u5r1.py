"""U5r1 server side (decision 0130): the per-person theme, the shell that renders it before first
paint, and the administrator-only components page."""

import json
import re
from typing import Any, cast

import pytest
from django.test import Client

from base.accounts.models import InterfacePreference

from .authority_helpers import api_as
from .authority_helpers import users as users
from .authority_helpers import world as world

pytestmark = pytest.mark.django_db


def start_data(response: Any) -> dict[str, Any]:
    match = re.search(
        r'<script id="start-data" type="application/json">(.*?)</script>', response.content.decode()
    )
    assert match
    return cast(dict[str, Any], json.loads(match.group(1)))


def test_the_theme_defaults_to_the_device_and_is_saved_per_person(world, users):
    api = api_as(users["admin"])
    assert api.get("/api/v1/interface-preferences").json()["theme"] == "system"
    assert (
        api.patch("/api/v1/interface-preferences", {"theme": "dark"}, format="json").status_code
        == 200
    )
    assert api.get("/api/v1/interface-preferences").json()["theme"] == "dark"
    # a patch that does not name the theme keeps it
    api.patch(
        "/api/v1/interface-preferences", {"action_views": {"/projects": "list"}}, format="json"
    )
    assert api.get("/api/v1/interface-preferences").json()["theme"] == "dark"
    # it is private to the person
    assert (
        api_as(users["project_a1"]).get("/api/v1/interface-preferences").json()["theme"] == "system"
    )


@pytest.mark.parametrize("value", ["blue", "", None, 1])
def test_an_unknown_theme_is_rejected(world, users, value):
    response = api_as(users["admin"]).patch(
        "/api/v1/interface-preferences", {"theme": value}, format="json"
    )
    assert response.status_code == 400


@pytest.mark.parametrize("theme", ["light", "dark", "system"])
def test_the_shell_writes_the_theme_into_the_page_before_any_script_runs(world, users, theme):
    InterfacePreference.objects.update_or_create(user=users["admin"], defaults={"theme": theme})
    client = Client()
    client.force_login(users["admin"])
    response = client.get("/attention")
    assert response.status_code == 200
    html = response.content.decode()
    assert f'<html lang="en" data-theme="{theme}" data-theme-choice="{theme}">' in html
    assert html.index("/static/accounts/theme.js") < html.index('<script type="module"')
    assert start_data(response)["theme"] == theme


def test_a_person_with_no_saved_choice_follows_the_device(world, users):
    client = Client()
    client.force_login(users["project_a1"])
    assert 'data-theme-choice="system"' in client.get("/attention").content.decode()


def test_the_components_page_is_for_administrators_only(world, users):
    admin = Client()
    admin.force_login(users["admin"])
    assert admin.get("/design/components").status_code == 200
    for key in ("project_a1", "client_a"):
        other = Client()
        other.force_login(users[key])
        assert other.get("/design/components").status_code == 404
    assert Client().get("/design/components").status_code == 302  # sign in first


def test_the_components_page_is_in_no_menu(world, users):
    navigation = api_as(users["admin"]).get("/api/v1/navigation?version=2").json()
    routes = [item["route"] for app in navigation["apps"] for item in app["items"]]
    assert "/design/components" not in routes
