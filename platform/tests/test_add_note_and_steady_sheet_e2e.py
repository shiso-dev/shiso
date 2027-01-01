"""In the built browser app: a list keeps its name and gear beside the sentence about who may add,
and an incident stays where it is when its button goes."""

import re

import pytest
from playwright.sync_api import expect

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.m02_world import ensure_roles
from monitoring.tests.alerts_helpers import make_incident

from .test_add_and_take_over_e2e import person, pytestmark  # noqa: F401
from .test_u4a_e2e import authenticate
from .test_u5b_e2e import settled
from .test_web_e2e import page as page  # noqa: F401

REASON = "Only people with the permission Add clients and projects can add one."


@pytest.mark.parametrize("width", (1280, 390))
@pytest.mark.parametrize("path,title", (("/clients", "Clients"), ("/projects", "Projects")))
def test_the_list_keeps_its_name(page, live_server, world, path, title, width):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, person("ops", "operations", client=world.a))
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(live_server.url + path)
    settled(page)
    expect(page.get_by_text(REASON)).to_be_visible()
    heading = page.get_by_role("heading", name=title, level=1)
    assert heading.bounding_box()["width"] > 0
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_the_incident_stays_when_the_button_goes(page, live_server, world):  # noqa: F811
    ensure_roles()
    incident = make_incident(environment=world.envs["A1-prod"], subject="stopped")
    authenticate(page, live_server, person("dev", "developer", client=world.a))
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{live_server.url}/incidents/{incident.pk}")
    settled(page)
    sheet = page.locator("[data-record-sheet]")
    before = sheet.bounding_box()["y"]
    page.get_by_role("button", name="Acknowledge", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("textbox", name=re.compile("Note")).fill("Looking")
    dialog.get_by_role("button", name="Acknowledge", exact=True).click()
    expect(page.get_by_role("button", name="Acknowledge", exact=True)).to_have_count(0)
    settled(page)
    assert sheet.bounding_box()["y"] == before
