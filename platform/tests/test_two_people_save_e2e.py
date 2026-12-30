"""Two people have one record open and each changes another field: both changes stay, and the
history of each names only what that person changed."""

import re
from typing import Any

import pytest
from django.apps import apps
from playwright.sync_api import expect

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed

from .test_envlists_repair_e2e import EDIT, SLOW, press
from .test_u4a_e2e import authenticate
from .test_u5b_e2e import settled
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
SAVE = {"name": "Save changes", "exact": True}


def open_to_edit(page: Any, live_server: Any, name: str, path: str) -> None:
    authenticate(page, live_server, make_admin(name))
    page.goto(live_server.url + path)
    settled(page)
    press(page, page.get_by_role("button", **EDIT))
    expect(page.get_by_role("textbox", name="Location")).to_be_visible(timeout=SLOW)


def save(page: Any) -> None:
    press(page, page.get_by_role("button", **SAVE))
    expect(page.get_by_role("button", **EDIT)).to_be_visible(timeout=SLOW)


def changed_by(name: str) -> set[str]:
    values = apps.get_model("mail", "TrackingValue").objects.filter(message__author__username=name)
    return {value.field for value in values}


def test_both_changes_stay_and_each_history_line_names_its_own(page, live_server, world):  # noqa: F811
    ensure_roles()
    host = apps.get_model("agents", "Host").objects.create(
        name="web-1", created_by=make_admin("owner")
    )
    path = f"/hosts/{host.pk}"
    other = page.context.browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
    open_to_edit(page, live_server, "first", path)
    open_to_edit(other, live_server, "second", path)
    page.get_by_role("textbox", name="Provider").fill("Hetzner")
    save(page)
    other.get_by_role("textbox", name="Location").fill("Helsinki")
    save(other)
    host.refresh_from_db()
    assert (host.provider, host.location) == ("Hetzner", "Helsinki")
    assert (changed_by("first"), changed_by("second")) == ({"provider"}, {"location"})


def test_a_password_is_saved_with_the_host_the_form_showed(page, live_server):  # noqa: F811
    ensure_roles()
    servers = apps.get_model("mail_server", "MailServer").objects
    server = servers.create(name="SMTP", host="old.example.com", from_address="a@example.com")
    authenticate(page, live_server, make_admin("first"))
    page.goto(f"{live_server.url}/mail-servers/{server.pk}")
    settled(page)
    press(page, page.get_by_role("button", **EDIT))
    password = page.get_by_role("main").get_by_label(re.compile(r"^Password\b"))
    expect(password).to_be_visible(timeout=SLOW)
    servers.filter(pk=server.pk).update(host="other.example.com")  # somebody else moves it
    password.fill("mine")
    press(page, page.get_by_role("button", **SAVE))
    expect(page.get_by_role("button", **EDIT)).to_be_visible(timeout=SLOW)
    server.refresh_from_db()
    assert (server.host, server.read_password()) == ("old.example.com", "mine")
