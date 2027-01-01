"""Adding a client or a project: without View projects nothing is added, a person who is no
administrator sets only what the form offers, and the client is read again before the project."""

from typing import Any

import pytest

from base.accounts.models import PersonCapability
from base.configuration import declarations
from base.tenancy.api import ProjectSerializer
from base.tenancy.models import Client, Project

from .authority_helpers import world as world  # noqa: F401
from .invitations_grants_helpers import api_as
from .test_add_clients_and_projects import CLIENTS, PROJECTS, REASON, adder, lines_of

pytestmark = pytest.mark.django_db


def test_without_view_projects_nothing_is_added(world):
    user = adder(world, "client")
    PersonCapability.objects.create(user=user, capability="view_inventory", level="none")
    api = api_as(user)
    for url, body in ((CLIENTS, {"name": "x", "slug": "x"}), (PROJECTS, {"name": "x"})):
        assert api.post(url, {"client": world.a.pk, **body}, format="json").status_code == 403
    view = api.get("/api/v1/views/tenancy.client")
    if view.status_code == 200:
        assert view.json()["create"] == {"allowed": False, "reason": REASON, "quiet": True}
    assert not Client.objects.filter(name="x").exists()


def setting_field(level: str) -> str:
    """A setting an administrator can set on a record of `level`, as the form names it."""
    key, setting = next(
        (k, s) for k, s in sorted(declarations.installed().items()) if level in s.levels
    )
    kind = [setting.environment_types[0]] if setting.environment_types else []
    return "__".join([*key.split("."), *kind])


@pytest.mark.parametrize("level", ["client", "project"])
def test_fields_for_administrators_are_refused_on_adding(world, level):
    user = adder(world, "client")
    url = {"client": CLIENTS, "project": PROJECTS}[level]
    body: dict[str, Any] = {"client": {"slug": "x"}, "project": {"client": world.a.pk}}[level]
    refused: dict[str, Any] = {setting_field(level): "1"}
    if level == "client":
        refused["is_active"] = False
    for name, value in refused.items():
        response = api_as(user).post(url, {"name": "x", **body, name: value}, format="json")
        assert response.status_code == 400, (name, response.content)
        assert response.json() == {name: ["This field cannot be set."]}
    assert not Client.objects.filter(name="x").exists()
    assert not Project.objects.filter(name="x").exists()


def test_a_client_deactivated_meanwhile_takes_no_project(world, monkeypatch):
    user = adder(world, "environment")
    original = ProjectSerializer._lock_client

    def deactivated_first(self: Any, person: Any, pk: int) -> None:
        Client.objects.filter(pk=pk).update(is_active=False)
        original(self, person, pk)

    monkeypatch.setattr(ProjectSerializer, "_lock_client", deactivated_first)
    before = lines_of(user)
    response = api_as(user).post(PROJECTS, {"client": world.a.pk, "name": "x"}, format="json")
    assert response.status_code == 400, response.content
    assert not Project.objects.filter(name="x").exists()
    assert lines_of(user) == before
