"""Names and texts on the screens: what a person reads says what really happens."""

from typing import Any

import pytest
from django.conf import settings

from base.modules.api import changes_of
from base.modules.sync import DESCRIPTION
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.view_engine.declarations import walk
from base.view_engine.registry import declarations


def node(model: str, **wanted: str) -> Any:
    for found in walk(declarations()[model].form):
        if all(getattr(found, key, None) == value for key, value in wanted.items()):
            return found
    raise AssertionError(f"{model} has no node {wanted}")


def test_an_installed_module_does_not_ask_for_confirmation():
    chips = node("modules.Module", field="security_changes")
    assert chips.visible == ["!", ["state", "=", "installed"]]


@pytest.mark.parametrize("module", settings.SHISO_MODULES, ids=lambda m: m.name)
def test_no_module_lists_a_menu_label_twice(module):
    labels = [entry["label"] for entry in changes_of(module.name)["menus"]]
    assert len(labels) == len(set(labels)), labels


@pytest.mark.parametrize(
    "module", ["backup", "base", "discovery", "fleet", "mail", "monitoring", "workflows"]
)
def test_a_module_page_does_not_repeat_the_name_above_it(module):
    found = next(m for m in settings.SHISO_FOUND_MODULES if m.name == module)
    page = (found.path / DESCRIPTION).read_text(encoding="utf-8")
    assert f"<h1>{module}</h1>" not in page


def dicts(value: Any) -> Any:
    if isinstance(value, dict):
        yield value
    for child in value.values() if isinstance(value, dict) else value:
        if isinstance(child, (dict, list)):
            yield from dicts(child)


@pytest.mark.django_db
def test_nobody_is_offered_a_new_found_resource():
    api = api_as(make_admin("admin"))
    tree = api.get("/api/v1/navigation?version=2").json()
    lists = [n for n in dicts(tree) if n.get("route") == "/resources" and "creates" in n]
    assert lists and not any(n["creates"] for n in lists)
    assert api.post("/api/v1/models/discovery.resource/", {}, format="json").status_code in (
        403,
        405,
    )


def test_deactivating_a_client_says_what_happens():
    confirm = node("tenancy.Client", action="deactivate").confirm
    assert confirm == (
        "The client leaves the lists and gets no new projects or environments. "
        "Its data stays, and you can reactivate it later."
    )


def test_a_found_resource_has_a_flavour():
    assert node("discovery.Resource", field="flavor").label == "Flavour"
