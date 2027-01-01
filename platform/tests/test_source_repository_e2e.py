"""A repository in the browser: added from its project's tab, its Git host confirmed by the
fingerprint on the page, and "Verify". No Git host is asked: the worker does not run here."""

import re

import pytest
from playwright.sync_api import expect

from base.tests.outbox_helpers import committed
from fleet.operations.models import Operation
from source.models import Repository
from source.services import fingerprint
from source.tests.repository_helpers import HOST_KEY

from .test_jitter_e2e import open_page
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
ADDRESS = "git@93.184.215.14:acme/shop.git"  # a number, so that no name is looked up


def test_a_repository_from_its_project_to_a_check(page, live_server, ui_world):
    project = ui_world["prod"].project
    open_page(page, live_server, ui_world, f"/projects/{project.pk}")
    page.get_by_role("tab", name="Repositories").click()
    expect(
        page.get_by_text("Add the repository that holds this project's modules.")
    ).to_be_visible()
    page.get_by_role("button", name="Add", exact=True).click()
    page.get_by_role("textbox", name="Address").fill(ADDRESS)
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.locator("main h1")).to_have_text(ADDRESS)
    repository = Repository.objects.get()
    assert repository.project == project
    expect(page.get_by_text(repository.public_key)).to_be_visible()

    # The host showed a key that nobody has confirmed yet.
    Repository.objects.update(state="host_unknown", offered_host_key=HOST_KEY)
    page.reload()
    settled(page)
    expect(page.get_by_text(fingerprint(HOST_KEY))).to_be_visible()
    page.get_by_role("button", name="Confirm Git host").click()
    page.get_by_role("dialog").get_by_role("button", name="Confirm Git host").click()
    expect(page.get_by_role("status").get_by_text("Git host confirmed.")).to_be_visible()
    repository.refresh_from_db()
    assert (repository.host_key, repository.offered_host_key) == (HOST_KEY, "")

    page.get_by_role("button", name="Verify", exact=True).click()
    expect(page.get_by_role("status").get_by_text("Verification started.")).to_be_visible()
    button = page.get_by_role("button", name="Verify", exact=True)
    expect(button).to_have_attribute("aria-disabled", "true")
    # Why it is refused shows to who comes to the button, not to who has just pressed it.
    hint = page.get_by_text("SHISO is verifying this repository now.")
    expect(hint).to_be_hidden()
    page.mouse.move(0, 0)
    expect(hint).to_be_hidden()
    button.hover()
    expect(hint).to_be_visible()
    assert Operation.objects.filter(action_type="source.repository.verify").count() == 1
    # The worker is done: the page follows without a reload.
    Operation.objects.filter(action_type="source.repository.verify").update(state="succeeded")
    Repository.objects.update(state="works")
    expect(button).to_have_attribute("aria-disabled", "false", timeout=15_000)
    expect(page.locator("main").get_by_text("Works", exact=True)).to_be_visible()
    # What was only for setting it up is gone, and comes back when a person needs it again.
    key, host = page.get_by_text(repository.public_key), page.get_by_text(fingerprint(HOST_KEY))
    for state, shown in (("works", ()), ("key_refused", (key,)), ("host_changed", (host,))):
        Repository.objects.update(state=state)
        page.reload()
        settled(page)
        expect(page.get_by_text("Last checked", exact=True)).to_be_visible()
        for value in (key, host):
            expect(value).to_have_count(1 if value in shown else 0)
    Repository.objects.update(state="works")

    page.get_by_role("link", name=project.name).first.click()
    expect(page).to_have_url(re.compile(rf"/projects/{project.pk}\b"))
    page.get_by_role("tab", name="Repositories").click()
    expect(page.get_by_role("link", name=ADDRESS)).to_be_visible()
