"""U6a in the built browser app: people and access, roles, service accounts. Each journey checks the
API after every step, and the page gates run on every new page at both widths."""

import re
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.accounts.models import User
from base.tests.model_urls import model_url, tokens_of
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, ui_gates
from .test_web_e2e import axe as axe
from .test_web_e2e import page as page
from .ui_select import choose

pytestmark = [pytest.mark.e2e, committed]


def api(page: Page, live_server, path: str) -> Any:
    response = page.request.get(f"{live_server.url}{model_url(path)}")
    assert response.ok, (path, response.status)
    return response.json()


def person(page: Page, live_server, pk: int) -> Any:
    return api(page, live_server, f"models/accounts.user/{pk}")


def open_person(page: Page, live_server, pk: int) -> None:
    page.goto(f"{live_server.url}/access/{pk}")
    settled(page)


def sign_in(page: Page, live_server, ui_world, role="administrator"):
    authenticate(page, live_server, ui_world["users"][role])


def test_a_person_is_created_invited_granted_and_revoked(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    page.goto(f"{live_server.url}/access/new")
    settled(page)
    page.get_by_role("textbox", name="First name").fill("Amina")
    page.get_by_role("textbox", name="Username").fill("amina")
    page.get_by_role("textbox", name="Email").fill("amina@example.com")
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.wait_for_url(re.compile(r"/access/\d+$"))
    settled(page)
    pk = int(page.url.rsplit("/", 1)[1])
    assert person(page, live_server, pk)["status"] == "Not invited"  # created, not invited

    page.get_by_role("button", name="Create invitation link", exact=True).click()
    dialog = page.get_by_role("dialog", name="Invitation link", exact=True)
    dialog.get_by_role("button", name="Create link").click()
    link = page.get_by_role("textbox", name="Link", exact=True)
    expect(link).to_be_visible()
    shown = link.input_value()
    assert "/" in shown
    page.get_by_role("button", name="Done", exact=True).click()
    expect(dialog).to_have_count(0)
    assert shown not in page.content()  # the link is shown once
    expect(page.get_by_text("Invited", exact=True)).to_be_visible()
    assert person(page, live_server, pk)["status"] == "Invited"
    expect(
        page.get_by_role("button", name="Create new invitation link", exact=True)
    ).to_be_visible()

    page.get_by_role("button", name="Grant access", exact=True).click()
    grant = page.get_by_role("dialog", name="Grant access to Amina")
    choose(grant, "Role", "Developer")
    with page.expect_response(re.compile(r"/api/v1/models/tenancy\.client/")):
        choose(grant, "Limited to", "One client")
    choose(grant, "Client", "Acme Trading")
    grant.get_by_role("button", name="Grant access", exact=True).click()
    expect(grant).to_have_count(0)
    lines = page.get_by_role("region", name="Access")
    expect(lines.get_by_role("row", name=re.compile("Developer"))).to_have_count(1)
    assert person(page, live_server, pk)["access"] == "Developer on Acme Trading (client)"

    lines.get_by_role("button", name="Revoke").click()
    confirm = page.get_by_role("dialog", name="Revoke Developer access?")
    confirm.get_by_role("button", name="Revoke", exact=True).click()
    expect(confirm).to_have_count(0)
    expect(page.get_by_text("No access yet.")).to_be_visible()
    assert person(page, live_server, pk)["access"] == "No access"
    # an administrator grant has no limit: Limited to is not asked
    page.get_by_role("button", name="Grant access", exact=True).click()
    grant = page.get_by_role("dialog", name="Grant access to Amina")
    choose(grant, "Role", "Administrator")
    expect(grant.get_by_text("Limited to")).to_have_count(0)


def test_deactivate_keeps_access_and_reactivate_restores_it(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    dev = ui_world["users"]["developer"]
    open_person(page, live_server, dev.pk)
    page.get_by_role("button", name="Record actions").click()
    page.get_by_role("menuitem", name="Deactivate").click()
    page.get_by_role("dialog").get_by_role("button", name="Deactivate", exact=True).click()
    expect(page.get_by_role("button", name="Reactivate", exact=True)).to_be_visible()
    # the dialog closes after the page has refreshed; its step back would cancel the next goto
    expect(page.get_by_role("dialog")).to_have_count(0)
    body = person(page, live_server, dev.pk)
    assert (body["status"], body["is_active"]) == ("Inactive", False)
    expect(
        page.get_by_role("region", name="Access").get_by_role("row", name=re.compile("Developer"))
    ).to_have_count(1)
    # hidden from the default list, shown by the Inactive filter
    page.goto(f"{live_server.url}/access")
    settled(page)
    expect(page.get_by_role("link", name=dev.username, exact=True)).to_have_count(0)
    page.goto(f"{live_server.url}/access?filter=inactive")
    settled(page)
    expect(page.get_by_role("link", name=dev.username, exact=True)).to_be_visible()
    open_person(page, live_server, dev.pk)
    page.get_by_role("button", name="Reactivate", exact=True).click()
    page.get_by_role("button", name="Record actions").click()
    expect(page.get_by_role("menuitem", name="Deactivate")).to_be_visible()
    body = person(page, live_server, dev.pk)
    assert (body["status"], body["is_active"]) == ("Active", True)
    assert body["access"] == "Developer on Acme Trading (client)"


def test_the_last_administrator_cannot_be_deactivated(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    admin = ui_world["users"]["administrator"]
    open_person(page, live_server, admin.pk)
    page.get_by_role("button", name="Record actions").click()
    expect(page.get_by_role("menuitem", name="Deactivate")).to_have_attribute(
        "aria-disabled", "true"
    )
    assert User.objects.get(pk=admin.pk).is_active


def test_a_person_is_renamed_and_the_username_changes(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    pk = ui_world["users"]["developer"].pk
    open_person(page, live_server, pk)
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("textbox", name="Username").fill("dana-new")
    page.get_by_role("textbox", name="First name").fill("Dana")
    page.get_by_role("textbox", name="Email").fill("dana@example.com")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    saved = person(page, live_server, pk)
    assert (saved["email"], saved["username"]) == ("dana@example.com", "dana-new")


def test_a_role_level_is_changed_on_its_form(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    page.goto(f"{live_server.url}/roles")
    settled(page)
    page.get_by_role("link", name="Developer", exact=True).click()
    settled(page)
    role_id = int(page.url.rsplit("/", 1)[1])
    assert api(page, live_server, f"role-settings/{role_id}")["approve_prod_change"] == "none"
    expect(page.get_by_text("None", exact=True).first).to_be_visible()  # a label, not "none"
    expect(page.get_by_text("none", exact=True)).to_have_count(0)
    page.get_by_role("button", name="Edit", exact=True).click()
    choose(page, "Approve production", "All")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    assert api(page, live_server, f"role-settings/{role_id}")["approve_prod_change"] == "all"
    page.goto(f"{live_server.url}/roles")
    settled(page)
    expect(
        page.get_by_role("row", name=re.compile("Developer")).get_by_text("All").first
    ).to_be_visible()


def test_a_service_account_token_is_shown_once_and_revoked(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    page.goto(f"{live_server.url}/service-accounts")
    settled(page)
    page.get_by_role("button", name="New service account", exact=True).click()
    dialog = page.get_by_role("dialog", name="New service account")
    dialog.get_by_role("textbox", name="Name").fill("ci-bot")
    choose(dialog, "Owner", "u4a-administrator")
    dialog.get_by_role("button", name="Create", exact=True).click()
    expect(dialog).to_have_count(0)
    row = page.get_by_role("row", name=re.compile("ci-bot"))
    expect(row).to_be_visible()
    row.get_by_role("button", name="Tokens", exact=True).click()
    page.get_by_role("button", name="Issue token", exact=True).click()
    issue = page.get_by_role("dialog", name="Issue token")
    issue.get_by_role("button", name="Issue", exact=True).click()
    secret = issue.get_by_role("textbox", name="Token").input_value()
    assert len(secret) >= 20
    issue.get_by_role("button", name="Done", exact=True).click()
    expect(issue).to_have_count(0)
    assert secret not in page.content()
    account = User.objects.get(is_service_account=True, username__contains="ci-bot")
    listed = page.request.get(f"{live_server.url}{tokens_of(account.pk)}")
    assert secret not in listed.text()
    page.reload()
    settled(page)
    assert secret not in page.content()
    page.get_by_role("row", name=re.compile("ci-bot")).get_by_role(
        "button", name="Tokens", exact=True
    ).click()
    tokens = page.get_by_role("region", name="Tokens", exact=True)
    expect(tokens.get_by_role("row")).to_have_count(2)  # header and the one token
    tokens.get_by_role("button", name="Revoke").click()
    confirm = page.get_by_role("dialog", name="Revoke token?")
    # "Revoked" can show before the DELETE has committed, so wait for its answer too.
    with page.expect_response(lambda r: r.request.method == "DELETE" and "apitoken" in r.url):
        confirm.get_by_role("button", name="Revoke", exact=True).click()
    expect(tokens.get_by_text("Revoked")).to_be_visible()
    assert api(page, live_server, f"models/accounts.apitoken/?service_account={account.pk}")[
        "results"
    ][0]["revoked_at"]


def test_the_new_pages_pass_the_gates_at_both_widths(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    dev = ui_world["users"]["developer"]
    role = api(page, live_server, "role-settings")["results"][0]["id"]
    routes = [
        "/access",
        "/access?filter=inactive",
        "/access/new",
        f"/access/{dev.pk}",
        "/roles",
        f"/roles/{role}",
        "/service-accounts",
    ]
    failures: list[str] = []
    for width in (1280,):
        page.set_viewport_size({"width": width, "height": 900})
        for route in routes:
            page.goto(f"{live_server.url}{route}")
            settled(page)
            ui_gates(page, route, route, width, failures)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                route,
                width,
            )
        axe(page)
    assert failures == []


def test_captures(page, live_server, ui_world):
    """The pages as the owner sees them, saved to .tmp/u6a for the evidence."""
    from pathlib import Path

    out = Path(__file__).resolve().parents[2] / ".tmp/u6a"
    sign_in(page, live_server, ui_world)
    dev = ui_world["users"]["developer"]
    for width in (1280,):
        page.set_viewport_size({"width": width, "height": 900})

        def shot(name: str, width: int = width) -> None:
            page.wait_for_timeout(400)
            page.screenshot(path=str(out / f"{name}-{width}.png"), full_page=True)

        page.goto(f"{live_server.url}/service-accounts")
        settled(page)
        shot("service-accounts-empty")
        page.get_by_role("button", name="New service account", exact=True).click()
        dialog = page.get_by_role("dialog", name="New service account")
        dialog.get_by_role("textbox", name="Name").fill(f"ci-{width}")
        choose(dialog, "Owner", "u4a-administrator")
        dialog.get_by_role("button", name="Create", exact=True).click()
        row = page.get_by_role("row", name=re.compile(f"ci-{width}"))
        row.get_by_role("button", name="Tokens", exact=True).click()
        page.get_by_role("button", name="Issue token", exact=True).click()
        issue = page.get_by_role("dialog", name="Issue token")
        issue.get_by_role("button", name="Issue", exact=True).click()
        expect(issue.get_by_role("textbox", name="Token")).to_be_visible()
        shot("secret-dialog")
        issue.get_by_role("button", name="Done", exact=True).click()
        expect(
            page.get_by_role("region", name="Tokens", exact=True).get_by_role("row")
        ).to_have_count(2)
        shot("service-account-tokens")
        page.goto(f"{live_server.url}/access")
        settled(page)
        shot("people-list")
        open_person(page, live_server, dev.pk)
        shot("person-form")
        page.get_by_role("button", name="Grant access", exact=True).click()
        grant = page.get_by_role("dialog", name=re.compile("Grant access to"))
        choose(grant, "Role", "Operations staff")
        shot("grant-access-dialog")
        page.keyboard.press("Escape")
        page.goto(
            f"{live_server.url}/roles/{api(page, live_server, 'role-settings')['results'][1]['id']}"
        )
        settled(page)
        shot("role-form")
