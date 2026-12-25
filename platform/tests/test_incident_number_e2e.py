"""The number of incidents in a row is a link to the tab Incidents, by mouse and by finger, and on a
phone the help at Status stands beside the word."""

from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from monitoring.tests.alerts_helpers import make_incident

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]


def on_the_incidents_tab(page, env) -> None:  # noqa: F811
    expect(page.get_by_role("tab", name="Incidents")).to_have_attribute("aria-selected", "true")
    assert urlsplit(page.url).fragment == "tab=incidents_tab"
    assert str(env.pk) in page.url


@pytest.fixture
def broken(world):  # noqa: F811
    ensure_roles()
    env = world.envs["A1-stg"]
    for n, event in enumerate(("agent_offline", "disk_usage_high")):
        make_incident(environment=env, subject=f"down {n}", event_type=event)
    return env


@pytest.mark.parametrize("where", ["list", "project"])
def test_a_click_on_the_number_opens_the_incidents(page, live_server, broken, where):  # noqa: F811
    authenticate(page, live_server, make_admin("number-admin"))
    path = "/environments" if where == "list" else f"/projects/{broken.project_id}"
    page.goto(live_server.url + path)
    page.get_by_role("link", name="2", exact=True).click()
    on_the_incidents_tab(page, broken)


@pytest.mark.parametrize("where", ["list", "project"])
def test_enter_on_the_number_opens_the_incidents(page, live_server, broken, where):  # noqa: F811
    authenticate(page, live_server, make_admin("number-admin"))
    path = "/environments" if where == "list" else f"/projects/{broken.project_id}"
    page.goto(live_server.url + path)
    number = page.get_by_role("link", name="2", exact=True)
    page.get_by_role("row").filter(has=number).focus()
    for _ in range(12):  # the grid's arrows walk the row to its links
        if number.evaluate("e => e === document.activeElement"):
            break
        page.keyboard.press("ArrowRight")
    expect(number).to_be_focused()
    page.keyboard.press("Enter")
    on_the_incidents_tab(page, broken)


@pytest.mark.parametrize("where", ["list", "project"])
def test_on_a_phone_a_tap_opens_them_and_the_help_stands_at_status(
    page, live_server, broken, where
):  # noqa: F811
    context = page.context.browser.new_context(
        viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True
    )
    phone = context.new_page()
    authenticate(phone, live_server, make_admin("number-admin"))
    path = "/environments" if where == "list" else f"/projects/{broken.project_id}"
    phone.goto(live_server.url + path)
    address = phone.url
    phone.get_by_role("button", name="Help: Status").first.tap()
    expect(phone.get_by_role("tooltip")).to_contain_text("Open incident: ")
    assert phone.url == address  # the help does not open the row
    phone.get_by_role("link", name="2", exact=True).tap()
    on_the_incidents_tab(phone, broken)
    context.close()


def test_enter_on_a_row_still_opens_the_environment(page, live_server, broken):  # noqa: F811
    authenticate(page, live_server, make_admin("number-admin"))
    page.goto(f"{live_server.url}/projects/{broken.project_id}")
    page.get_by_role("row").filter(has_text=broken.name).focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("tab", name="Summary")).to_have_attribute("aria-selected", "true")
