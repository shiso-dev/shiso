"""Service accounts in the built browser app: an administrator makes an account on its own page,
issues a token, revokes it and deactivates the account, at 1440 and 375 px and by keyboard only."""

import re

import pytest
from playwright.sync_api import Locator, Page, expect

from base.accounts import services as accounts
from base.accounts.models import ApiToken, Role, User
from base.tenancy.models import Client
from base.tests.invitations_grants_helpers import make_user
from base.tests.outbox_helpers import committed
from base.tracking import track

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import axe as axe
from .test_web_e2e import page as page
from .ui_select import choose

pytestmark = [pytest.mark.e2e, committed]


def press(page: Page, target: Locator, keyboard: bool) -> None:
    if keyboard and target.get_attribute("role") == "option":
        expect(target).to_be_visible()
        page.keyboard.press("Enter")  # focus stays in the field, which takes the first match
        return
    if not keyboard:
        target.click()
        return
    expect(target).to_be_enabled()
    target.focus()
    page.keyboard.press("Enter")


def make_account(page: Page, live_server, keyboard: bool) -> User:
    page.goto(f"{live_server.url}/service-accounts")
    settled(page)
    press(page, page.get_by_role("button", name="New", exact=True), keyboard)
    # nothing that only a saved account has
    expect(page.get_by_text("Created", exact=True)).to_have_count(0)
    expect(page.get_by_text("Status", exact=True)).to_have_count(0)
    expect(page.get_by_role("heading", name="Access")).to_have_count(0)
    page.get_by_role("textbox", name="Name").fill("ci-bot")
    page.get_by_role("combobox", name="Owner", exact=True).fill("u4a-admin")
    press(page, page.get_by_role("option", name="u4a-administrator"), keyboard)
    press(page, page.get_by_role("button", name="Save changes", exact=True), keyboard)
    page.wait_for_url(re.compile(r"/service-accounts/\d+$"))
    settled(page)
    return User.objects.get(username="svc-ci-bot")


@pytest.mark.parametrize(("width", "keyboard"), [(1440, False), (375, False), (1440, True)])
def test_an_account_and_its_token_from_start_to_end(page, live_server, ui_world, width, keyboard):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=live_server.url)
    page.set_viewport_size({"width": width, "height": 900})
    account = make_account(page, live_server, keyboard)

    press(page, page.get_by_role("button", name="Issue token", exact=True), keyboard)
    issue = page.get_by_role("dialog", name="Issue token")
    press(page, issue.get_by_role("button", name="Issue", exact=True), keyboard)
    field = issue.get_by_role("textbox", name="Token")
    whole = "f => f.scrollWidth <= f.clientWidth && f.scrollHeight <= f.clientHeight"
    assert field.evaluate(whole)  # no part of the token is off the edge
    secret = field.input_value()
    assert len(secret) >= 20
    press(page, issue.get_by_role("button", name="Copy token", exact=True), keyboard)
    expect(issue.get_by_role("button", name="Copied", exact=True)).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()") == secret
    page.keyboard.press("Escape")
    expect(issue).to_be_visible()  # only Done and the cross close a shown token
    press(page, issue.get_by_role("button", name="Done", exact=True), keyboard)
    expect(issue).to_have_count(0)
    assert secret not in page.content()
    page.reload()
    settled(page)
    assert secret not in page.content()

    tokens = page.get_by_role("region", name="Tokens", exact=True)
    revoke = tokens.get_by_role("button", name="Revoke", exact=True)
    box = revoke.bounding_box()
    assert box and box["x"] >= 0 and box["x"] + box["width"] <= width  # no sideways scroll
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    axe(page)
    press(page, revoke, keyboard)
    confirm = page.get_by_role("dialog", name="Revoke token?")
    press(page, confirm.get_by_role("button", name="Revoke", exact=True), keyboard)
    expect(tokens).to_contain_text("Revoked")
    assert ApiToken.objects.get(service_account=account).revoked_at
    # a token that is still good when the account is deactivated
    accounts.issue_api_token(ui_world["users"]["administrator"], account)
    page.reload()
    settled(page)

    # the owner leads to the person; nothing on the record can be edited
    expect(page.get_by_role("link", name="u4a-administrator", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Edit", exact=True)).to_have_count(0)
    press(page, page.get_by_role("button", name="Log note", exact=True), keyboard)
    note = page.locator("main textarea:visible").last
    note.fill("Used by the release pipeline.")
    note.press("Control+Enter")
    expect(page.get_by_text("Used by the release pipeline.")).to_be_visible()

    press(page, page.get_by_role("button", name="Record actions"), keyboard)
    press(page, page.get_by_role("menuitem", name="Clear history", exact=True), keyboard)
    clear = page.get_by_role("dialog")
    press(page, clear.get_by_role("button", name="Cancel", exact=True), keyboard)
    expect(clear).to_have_count(0)
    press(page, page.get_by_role("button", name="Record actions"), keyboard)
    press(page, page.get_by_role("menuitem", name="Deactivate"), keyboard)
    confirm = page.get_by_role("dialog", name="Deactivate svc-ci-bot?")
    expect(confirm).to_contain_text("Its tokens stop working straight away.")
    press(page, confirm.get_by_role("button", name="Deactivate", exact=True), keyboard)
    said = page.get_by_role("list", name="Notifications")  # the status region says it too
    expect(said.get_by_text("svc-ci-bot was deactivated.")).to_be_visible()
    expect(page.get_by_role("button", name="Undo")).to_have_count(0)
    expect(page.get_by_role("button", name="Issue token")).to_have_count(0)
    expect(tokens).to_contain_text("Account inactive")  # without a reload
    # a closed window takes its step out of the browser's history; a goto before that is aborted
    expect(page.get_by_role("dialog")).to_have_count(0)
    settled(page)
    account.refresh_from_db()
    assert not account.is_active
    page.goto(f"{live_server.url}/service-accounts")
    settled(page)
    row = page.get_by_role("row").filter(has_text="svc-ci-bot")
    expect(row).to_contain_text("Inactive")


def test_access_is_given_on_the_record_and_never_beyond_the_owner(page, live_server, ui_world):
    admin = ui_world["users"]["administrator"]
    owner = make_user("svc-owner")
    client = Client.objects.create(name="Owned", slug="owned")
    track(client, None)
    account = accounts.create_service_account(admin, owner, "bare")
    authenticate(page, live_server, admin)
    page.goto(f"{live_server.url}/service-accounts/{account.pk}")
    settled(page)
    page.get_by_role("button", name="Grant access", exact=True).click()
    dialog = page.get_by_role("dialog", name="Grant access to svc-bare")
    choose(dialog, "Role", "Developer")
    choose(dialog, "Limited to", "One client")
    choose(dialog, "Client", "Owned")
    give = dialog.get_by_role("button", name="Grant access", exact=True)
    give.click()
    refused = page.get_by_role("dialog", name="Could not do that")
    expect(refused).to_contain_text("only be given access where its owner has access")
    refused.get_by_role("button", name="Close", exact=True).last.click()
    expect(refused).to_have_count(0)
    accounts.create_grant(admin, owner, Role.objects.get(key="developer"), client)
    give.click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("region", name="Access", exact=True)).to_contain_text("Developer")
