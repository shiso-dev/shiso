"""An administrator uses Settings > Secrets and Settings > Audit log in a real browser (M06-4)."""

import pytest
from playwright.sync_api import expect

from base.audit import services as audit
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from base.vault import services as vault

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
SENTINEL = "browser-secret-value-7731"


def test_an_administrator_sets_a_secret_that_is_never_shown_back(page, live_server):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, make_admin("vault-admin"))
    page.goto(live_server.url + "/access")
    tabs = page.get_by_role("tablist", name="Settings", exact=True)
    tabs.get_by_role("tab", name="Secrets", exact=True).click()
    expect(page).to_have_url(live_server.url + "/secrets")
    page.get_by_role("button", name="New secret", exact=True).click()
    page.get_by_role("textbox", name="Name", exact=True).fill("smtp.password")
    value = page.get_by_label("Value", exact=True)
    expect(value).to_have_attribute("type", "password")
    value.fill(SENTINEL)
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_role("heading", name="smtp.password", level=1)).to_be_visible()
    assert vault.get("smtp.password") == SENTINEL
    assert SENTINEL not in page.content()


def test_an_administrator_reads_the_audit_log_and_filters_it(page, live_server):  # noqa: F811
    ensure_roles()
    admin = make_admin("audit-admin")
    audit.record(admin, "grant.created", ("accounts.grant", "7"), detail={"role": "developer"})
    audit.record(None, "api_token.revoked", ("accounts.apitoken", "9"))
    authenticate(page, live_server, admin)
    page.goto(live_server.url + "/access")
    tabs = page.get_by_role("tablist", name="Settings", exact=True)
    tabs.get_by_role("tab", name="Audit log", exact=True).click()
    expect(page).to_have_url(live_server.url + "/audit-log")
    expect(page.get_by_role("row").filter(has_text="grant.created")).to_be_visible()
    expect(page.get_by_role("row").filter(has_text="api_token.revoked")).to_be_visible()
    expect(page.get_by_role("button", name="New", exact=False)).to_have_count(0)
    page.get_by_role("row").filter(has_text="grant.created").get_by_role(
        "link", name="grant.created"
    ).click()
    expect(page.get_by_text("Detail")).to_be_visible()
    expect(page.get_by_role("button", name="Edit", exact=True)).to_have_count(0)
