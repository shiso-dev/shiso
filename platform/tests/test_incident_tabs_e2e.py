"""The Incidents tab in a real browser: the latest five with the active ones first, "View all" to
the list filtered to the record, Back to the tab, the empty and the failed tab, no tab on New, and
the incident form's tracker."""

from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from monitoring.tests.alerts_helpers import make_incident

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]


def test_the_incidents_tab_lists_five_opens_the_filtered_list_and_comes_back(
    page, live_server, world
):  # noqa: F811
    ensure_roles()
    env = world.envs["A1-stg"]
    now = timezone.now()
    for n in range(6):
        make_incident(
            environment=env, state="recovered", subject=f"recovered {n}",
            event_type="endpoint_failing", last_seen_at=now - timedelta(minutes=n),
        )  # fmt: skip
    active = make_incident(
        environment=env, subject="still open", last_seen_at=now - timedelta(days=1)
    )
    make_incident(environment=world.envs["B1-stg"], subject="someone else's")
    authenticate(page, live_server, make_admin("tab-admin"))
    page.goto(f"{live_server.url}/environments/{env.pk}#tab=incidents_tab")
    panel = page.get_by_role("tabpanel")
    expect(panel.get_by_role("listitem")).to_have_count(5)
    expect(panel.get_by_role("listitem").first).to_contain_text("Open")
    # on the record's own page a row is named by its kind, not by the record once more
    expect(panel.get_by_role("listitem").first).to_contain_text(active.rule.label)
    expect(panel.get_by_text("still open")).to_have_count(0)
    expect(panel.get_by_text("someone else's")).to_have_count(0)

    panel.get_by_role("link", name="View all", exact=True).click()
    expect(page.get_by_text("recovered 5")).to_be_visible()
    assert f"environment={env.pk}" in urlsplit(page.url).query
    expect(page.get_by_text("still open")).to_be_visible()
    expect(page.get_by_text("someone else's")).to_have_count(0)
    page.go_back()
    expect(panel.get_by_role("listitem")).to_have_count(5)
    assert urlsplit(page.url).fragment == "tab=incidents_tab"

    panel.get_by_role("link", name=active.rule.label).click()
    tracker = page.get_by_role("list", name="Progress")
    expect(tracker.get_by_role("listitem")).to_have_count(3)
    assert urlsplit(page.url).path == f"/incidents/{active.pk}"
    expect(tracker.locator('[aria-current="step"]')).to_contain_text("Open")


def test_an_empty_tab_says_so_a_failed_one_offers_a_retry_and_new_has_none(
    page, live_server, world
):  # noqa: F811
    ensure_roles()
    env = world.envs["A1-stg"]
    authenticate(page, live_server, make_admin("tab-admin"))
    page.goto(f"{live_server.url}/environments/{env.pk}#tab=incidents_tab")
    expect(page.get_by_role("tabpanel").get_by_text("No incidents yet.")).to_be_visible()

    page.route(
        "**/api/v1/models/monitoring.incident/?*",
        lambda route: route.fulfill(status=500, content_type="application/json", body="{}"),
    )
    page.reload()
    failed = page.get_by_role("tabpanel")
    expect(failed.get_by_text("Could not load the incidents.")).to_be_visible()
    expect(failed.get_by_role("button", name="Try again")).to_be_visible()

    page.goto(f"{live_server.url}/environments/new")
    expect(page.get_by_role("button", name="Save changes")).to_be_visible()
    expect(page.get_by_role("tab", name="Incidents")).to_have_count(0)
    expect(page.get_by_role("tab", name="Operations")).to_have_count(0)
