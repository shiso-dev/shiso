"""M06-5b: the Settings > Alerts journey on the engine's own screens: set up an outgoing mail server
against a fake SMTP server, send the test email, add a signed webhook through its form, see a failed
row in the delivery log; the screens are absent for everyone but administrators."""

import re

import pytest
from playwright.sync_api import Locator, expect

from base.tests.authority_helpers import grant, make_user
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from monitoring.tests.channel_helpers import (
    closed_port,
    fake_smtp,
    make_channel,
    make_incident,
    make_world,
    mod,
)

from .test_u4a_e2e import authenticate
from .test_u5b_e2e import settled
from .test_web_e2e import axe
from .test_web_e2e import page as page
from .ui_select import choose

pytestmark = [pytest.mark.e2e, committed]

PASSWORD = "e2e-smtp-password-m065"


def field(form: Locator, label: str) -> Locator:
    return form.get_by_label(re.compile(rf"^{label}\b"))


@pytest.fixture
def world():
    ensure_roles()
    admin = make_admin("alerts-admin")
    developer = make_user("alerts-dev")
    grant(developer, "developer")
    return admin, developer, make_world()[2]


def test_an_administrator_sets_up_mail_adds_a_webhook_and_reads_the_delivery_log(
    page, live_server, world
):
    admin, _, env = world
    authenticate(page, live_server, admin)
    with fake_smtp() as smtp:
        page.goto(f"{live_server.url}/mail-servers")
        settled(page)
        page.get_by_role("button", name="New mail server").click()
        expect(page.get_by_role("button", name="Save")).to_be_visible()
        form = page.get_by_role("main")
        field(form, "Name").fill("Company SMTP")
        field(form, "Host").fill("127.0.0.1")
        field(form, "Port").fill(str(smtp.port))
        field(form, "Timeout").fill("5")
        field(form, "Order").fill("10")
        form.get_by_role("checkbox", name="Active").check()
        choose(form, "Security", "None")
        field(form, "User").fill("mailer")
        field(form, "Password").fill(PASSWORD)
        field(form, "From address").fill("shiso@example.com")
        form.get_by_role("button", name="Save").click()
        expect(page.get_by_role("button", name="Send test email")).to_be_visible()
        assert PASSWORD not in page.content()  # write-only: never shown back
        page.reload()
        settled(page)
        assert PASSWORD not in page.content()
        page.get_by_role("button", name="Send test email").click()
        expect(page.get_by_text("Test email sent.").first).to_be_visible()
    assert [m["to"] for m in smtp.messages] == [[admin.email]]
    assert smtp.logins == [("mailer", PASSWORD)]

    page.goto(f"{live_server.url}/channels")
    settled(page)
    page.get_by_role("button", name="New alert channel").click()
    expect(page.get_by_role("button", name="Save")).to_be_visible()
    form = page.get_by_role("main")
    field(form, "Name").fill("Partner hook")
    choose(form, "Kind", "Signed webhook")
    field(form, "URL").fill("http://10.0.0.5/hook")  # refused: not https, private
    field(form, "Signing secret").fill("whsec_" + "QUJD" * 8)
    field(form, "Timeout").fill("10")
    form.get_by_role("checkbox", name="Active").check()
    form.get_by_role("button", name="Save").click()
    expect(page.get_by_role("alert").first).to_be_visible()
    field(form, "URL").fill("https://93.184.216.34/hook")
    form.get_by_role("button", name="Save").click()
    expect(page.get_by_role("heading", name="Partner hook")).to_be_visible()
    assert "whsec_" not in page.content()

    make_channel("email", "Email")
    from base.mail_server.models import MailServer

    MailServer.objects.update(port=closed_port())
    mod("dispatch").dispatch(make_incident(env), "opened")
    mod("delivery").send_due()
    page.goto(f"{live_server.url}/delivery-log")
    settled(page)
    expect(page.get_by_role("main").get_by_text("Failed", exact=True).first).to_be_visible()
    assert PASSWORD not in page.content()
    axe(page)


def test_the_screens_are_absent_for_everyone_but_administrators(page, live_server, world):
    admin, developer, _ = world
    settings_tab = page.get_by_role("tablist", name="Settings").get_by_role("tab")
    authenticate(page, live_server, admin)
    page.goto(f"{live_server.url}/alerts")  # the old address opens the Rules list
    settled(page)
    page.wait_for_url("**/alert-rules")
    # the alert setup is in Settings, on tabs of its own
    for name in ("Alert rules", "Alert channels", "Alert recipients", "Maintenance windows"):
        expect(settings_tab.filter(has_text=name)).to_have_count(1)
    # the Monitoring app has the lists a person reads in its header
    page.goto(f"{live_server.url}/incidents")
    settled(page)
    menu = page.get_by_role("navigation", name="Main menu")
    expect(menu.get_by_role("link")).to_have_text(["Incidents", "Delivery log"])
    page.goto(f"{live_server.url}/mail-servers")  # a Settings page, so the Settings tabs show
    expect(settings_tab.filter(has_text="Outgoing mail")).to_have_count(1)
    page.goto("about:blank")  # a late answer to this page would sign the administrator back in
    page.context.clear_cookies()
    authenticate(page, live_server, developer)
    page.goto(f"{live_server.url}/")
    settled(page)
    assert settings_tab.filter(has_text="Outgoing mail").count() == 0
    for path in ("/alerts", "/alert-rules", "/channels", "/mail-servers", "/delivery-log"):
        page.goto(f"{live_server.url}{path}")
        expect(
            page.get_by_text("Not allowed")
            .or_(page.get_by_text("Page not found"))
            .or_(page.get_by_role("heading", name="Not Found", exact=True))
        ).to_be_visible()
