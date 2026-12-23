"""Decision 0176, Q8, in the browser: every destructive verb is in the gear, asks
"<Verb> <name>?", can be cancelled without a change, and after confirming a toast names the
record and the record shows its new state."""

import pytest
from playwright.sync_api import Page, expect

from base.accounts.models import Role, User
from base.tenancy.models import Client
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def gear(page: Page):
    return page.get_by_role("button", name="Record actions")


def open_verb(page: Page, verb: str, name: str):
    """The verb is not a header button; it is in the gear, and opens the confirmation."""
    expect(page.locator("main").get_by_role("button", name=verb, exact=True)).to_have_count(0)
    gear(page).click()
    page.get_by_role("menuitem", name=verb).click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("heading", name=f"{verb} {name}?")).to_be_visible()
    return dialog


def test_deactivate_on_a_person_asks_first_then_toasts_and_shows_inactive(
    page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    person = User.objects.get(username="u4a-developer")
    page.goto(f"{live_server.url}/access/{person.pk}")
    settled(page)
    name = person.get_full_name() or person.username
    dialog = open_verb(page, "Deactivate", name)
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    person.refresh_from_db()
    assert person.is_active
    dialog = open_verb(page, "Deactivate", name)
    dialog.get_by_role("button", name="Deactivate").click()
    expect(page.get_by_role("status").filter(has_text=f"{name} was deactivated")).to_be_visible()
    # The history says "Active: Yes → No"; the record itself no longer says Active.
    expect(page.locator("main [class*=sheet]").first).not_to_contain_text("Active")
    person.refresh_from_db()
    assert not person.is_active


def test_people_and_roles_have_the_gear_and_their_history(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    person = User.objects.get(username="u4a-developer")
    for route, pk in (("/access", person.pk), ("/roles", Role.objects.get(key="developer").pk)):
        page.goto(f"{live_server.url}{route}/{pk}")
        settled(page)
        expect(page.get_by_role("region", name="Record history", exact=True)).to_be_visible()
    # Roles carry no destructive verb today, so the gear is only required where a verb exists.
    page.goto(f"{live_server.url}/access/{person.pk}")
    settled(page)
    expect(gear(page)).to_be_visible()


def test_delete_on_a_client_asks_first_then_toasts_and_leaves_the_record(
    page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    client = Client.objects.create(name="Gone Trading", slug="gone-trading")
    page.goto(f"{live_server.url}/clients/{client.pk}")
    settled(page)
    dialog = open_verb(page, "Delete", "Gone Trading")
    dialog.get_by_role("button", name="Cancel").click()
    assert Client.objects.filter(pk=client.pk).exists()
    dialog = open_verb(page, "Delete", "Gone Trading")
    dialog.get_by_role("button", name="Delete").click()
    expect(page.get_by_role("status").filter(has_text="Gone Trading was deleted")).to_be_visible()
    assert not Client.objects.filter(pk=client.pk).exists()


def test_revoke_on_a_server_asks_first_then_toasts_and_shows_revoked(page, live_server, ui_world):
    from fleet.tests.agents_helpers import make_host

    authenticate(page, live_server, ui_world["users"]["administrator"])
    host = make_host("revoke-host", enrolled=True)
    page.goto(f"{live_server.url}/hosts/{host.pk}")
    settled(page)
    dialog = open_verb(page, "Revoke", "revoke-host")
    dialog.get_by_role("button", name="Cancel").click()
    host.refresh_from_db()
    assert host.state != "revoked"
    dialog = open_verb(page, "Revoke", "revoke-host")
    dialog.get_by_role("button", name="Revoke").click()
    expect(page.get_by_role("status").filter(has_text="revoke-host was revoked")).to_be_visible()
    expect(page.locator("main")).to_contain_text("Revoked")
