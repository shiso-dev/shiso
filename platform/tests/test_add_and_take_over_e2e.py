"""In the built browser app: a developer takes over an incident, a consultant only reads who may,
and a new consultant with "Only what they add" adds a client and a project and sees them."""

import re

import pytest
from playwright.sync_api import expect

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Client, Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_user
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from monitoring.tests.alerts_helpers import make_incident, model

from .test_u4a_e2e import authenticate
from .test_u5b_e2e import settled
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
REFUSAL = "Only people with the permission Take over incidents can acknowledge this."


def person(name: str, role: str, **place) -> User:
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key=role), **place)
    return user


def test_a_developer_takes_over_an_incident(page, live_server, world):  # noqa: F811
    ensure_roles()
    incident = make_incident(environment=world.envs["A1-prod"], subject="A1-prod: service stopped")
    developer = person("omar.farooq", "developer", client=world.a)
    User.objects.filter(pk=developer.pk).update(first_name="Omar", last_name="Farooq")
    authenticate(page, live_server, User.objects.get(pk=developer.pk))
    page.goto(f"{live_server.url}/incidents/{incident.pk}")
    expect(page.get_by_text("Nobody has taken this yet.")).to_be_visible()
    page.get_by_role("button", name="Acknowledge", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("textbox", name=re.compile("Note")).fill("Restarting at noon")
    dialog.get_by_role("button", name="Acknowledge", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_text("Restarting at noon")).to_be_visible()
    expect(page.get_by_text("Omar Farooq").first).to_be_visible()
    expect(page.get_by_text("Nobody has taken this yet.")).to_have_count(0)
    assert model("Incident").objects.get(pk=incident.pk).state == "acknowledged"


def test_who_may_not_take_over_reads_who_may(page, live_server, world):  # noqa: F811
    ensure_roles()
    incident = make_incident(environment=world.envs["A1-stg"], subject="A1-stg: service stopped")
    authenticate(page, live_server, person("fc", "functional_consultant", client=world.a))
    page.goto(f"{live_server.url}/incidents/{incident.pk}")
    expect(page.get_by_text("Nobody has taken this yet.")).to_be_visible()
    expect(page.get_by_text(REFUSAL)).to_be_visible()
    expect(page.get_by_role("button", name="Acknowledge", exact=True)).to_have_count(0)


def test_a_new_consultant_adds_a_client_and_a_project(page, live_server, world):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, person("new-fc", "functional_consultant", only_added=True))
    page.goto(live_server.url + "/clients")
    settled(page)
    expect(page.get_by_text(world.a.name, exact=True)).to_have_count(0)
    page.get_by_role("button", name="New", exact=True).click()
    page.get_by_role("textbox", name="Name", exact=True).fill("Fresh")
    page.get_by_role("textbox", name="Short name", exact=True).fill("fresh")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_role("heading", name="Fresh", level=1)).to_be_visible()
    client = Client.objects.get(slug="fresh")
    settled(page)
    page.goto(f"{live_server.url}/projects/new?client={client.pk}")
    page.get_by_role("textbox", name="Name", exact=True).fill("Shop")
    page.get_by_role("button", name="Save changes").click()
    expect(page.get_by_role("heading", name="Shop", level=1)).to_be_visible()
    assert Project.objects.get(name="Shop").client_id == client.pk
    settled(page)
    page.goto(live_server.url + "/clients")
    settled(page)
    expect(page.get_by_text("Fresh").first).to_be_visible()
