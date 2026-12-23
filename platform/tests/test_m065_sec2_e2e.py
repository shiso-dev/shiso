"""M06-5, second security review, B2 in the browser: a secret field left empty is not sent, so an
edit keeps the stored secret, a record can be made without one, and the next signing secret leaves
only through its own action. The first review's e2e types every secret; these do not."""

import re

import pytest
from playwright.sync_api import Locator, Page, expect

from base.mail_server.models import MailServer
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from monitoring.tests.channel_helpers import SPEC_SECRET, make_channel, mod

from .test_u4a_e2e import authenticate
from .test_u5b_e2e import settled
from .test_web_e2e import page as page
from .ui_select import choose

pytestmark = [pytest.mark.e2e, committed]
PASSWORD = "e2e-sec2-smtp-password"


def field(form: Locator, label: str) -> Locator:
    return form.get_by_label(re.compile(rf"^{label}\b"))


@pytest.fixture
def admin_page(page: Page, live_server):
    ensure_roles()
    authenticate(page, live_server, make_admin("sec2-e2e-admin"))
    return page


def test_editing_a_mail_server_without_retyping_the_password_keeps_it(admin_page, live_server):
    server = MailServer.objects.create(
        name="Company SMTP", host="smtp.example.com", from_address="shiso@example.com"
    )
    server.set_password(PASSWORD)
    admin_page.goto(f"{live_server.url}/mail-servers/{server.pk}")
    settled(admin_page)
    admin_page.get_by_role("button", name="Edit").click()
    form = admin_page.get_by_role("main")
    field(form, "Name").fill("Renamed SMTP")
    form.get_by_role("button", name="Save").click()
    expect(admin_page.get_by_role("heading", name="Renamed SMTP")).to_be_visible()
    server.refresh_from_db()
    assert server.name == "Renamed SMTP" and server.read_password() == PASSWORD


def test_a_mail_server_can_be_made_without_a_password(admin_page, live_server):
    admin_page.goto(f"{live_server.url}/mail-servers")
    settled(admin_page)
    admin_page.get_by_role("button", name="New mail server").click()
    expect(admin_page.get_by_role("button", name="Save")).to_be_visible()
    form = admin_page.get_by_role("main")
    field(form, "Name").fill("Open relay")
    field(form, "Host").fill("smtp.example.com")
    field(form, "From address").fill("shiso@example.com")
    form.get_by_role("button", name="Save").click()
    expect(admin_page.get_by_role("heading", name="Open relay")).to_be_visible()
    assert not MailServer.objects.get(name="Open relay").has_password()


def test_an_email_channel_is_made_through_its_form(admin_page, live_server):
    admin_page.goto(f"{live_server.url}/channels")
    settled(admin_page)
    admin_page.get_by_role("button", name="New alert channel").click()
    expect(admin_page.get_by_role("button", name="Save")).to_be_visible()
    form = admin_page.get_by_role("main")
    field(form, "Name").fill("Team email")
    choose(form, "Kind", "Email")
    form.get_by_role("button", name="Save").click()
    expect(admin_page.get_by_role("heading", name="Team email")).to_be_visible()
    assert mod("models").Channel.objects.get(name="Team email").kind == "email"


def test_a_webhook_saved_in_the_middle_of_a_rotation_keeps_the_next_secret_until_removed(
    admin_page, live_server
):
    channel = make_channel(
        "webhook",
        "Rotating hook",
        url="https://93.184.216.34/hook",
        secrets={"signing_secret": SPEC_SECRET, "signing_secret_next": SPEC_SECRET},
    )
    admin_page.goto(f"{live_server.url}/channels/{channel.pk}")
    settled(admin_page)
    admin_page.get_by_role("button", name="Edit").click()
    form = admin_page.get_by_role("main")
    field(form, "Name").fill("Rotating hook 2")
    form.get_by_role("button", name="Save").click()
    expect(admin_page.get_by_role("heading", name="Rotating hook 2")).to_be_visible()
    settled(admin_page)  # the refresh after a save redraws the gear menu
    assert channel.has_secret("signing_secret_next") and channel.has_secret("signing_secret")

    admin_page.get_by_role("button", name="Record actions").click()
    admin_page.get_by_role("menuitem", name="Remove next secret").click()
    dialog = admin_page.get_by_role("dialog")
    dialog.get_by_role("button", name="Remove next secret").click()
    expect(dialog).to_have_count(0)
    admin_page.reload()
    settled(admin_page)
    assert not channel.has_secret("signing_secret_next") and channel.has_secret("signing_secret")
    admin_page.get_by_role("button", name="Record actions").click()
    expect(admin_page.get_by_role("menuitem", name="Remove next secret")).to_have_count(0)
