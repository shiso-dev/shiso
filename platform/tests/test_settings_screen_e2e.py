"""An administrator edits a setting on the Configuration screen in a real browser (0173).

Wording the screen must show (the contract of these tests): the form fields are labelled
"Suggested minimum" and "Suggested maximum"; a value outside the range shows an alert-free status
text on the field containing "outside the suggested range"; a security setting adds
"security" to that text.
"""

import pytest
from playwright.sync_api import expect

from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.invitations_grants_helpers import make_admin, make_user
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


def open_setting(page, live_server, key: str) -> Setting:  # noqa: F811
    row = Setting.objects.get(key=key)
    page.goto(f"{live_server.url}/configuration/{row.pk}")
    return row


def save_value(page, value: str) -> None:  # noqa: F811
    page.get_by_role("button", name="Edit", exact=True).click()
    field = page.get_by_role("textbox", name="Value", exact=True)
    field.fill(value)
    page.get_by_role("button", name="Save changes", exact=True).click()


def test_an_administrator_opens_edits_and_saves_a_setting(page, live_server):  # noqa: F811
    ensure_roles()
    admin = make_admin("config-admin")
    authenticate(page, live_server, admin)
    page.goto(f"{live_server.url}/configuration")
    page.get_by_role("row").filter(has_text="base.error_retention_days").get_by_role(
        "link"
    ).first.click()
    save_value(page, "45")
    expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    row = Setting.objects.get(key="base.error_retention_days")
    assert row.value == "45"
    event = AuditEvent.objects.get(action="setting.changed")
    assert event.actor == admin and event.detail["new"] == "45"


def test_the_list_shows_every_declared_setting(page, live_server):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, make_admin("config-admin"))
    page.goto(f"{live_server.url}/configuration")
    expect(page.get_by_role("row").filter(has_text="base.list_page_size")).to_be_visible()
    # the list pages like every other list (base.list_page_size, 25): no pager of its own
    shown = Setting.objects.filter(section="").count()  # one with a section is not in this list
    assert shown > 25
    expect(page.get_by_role("row")).to_have_count(25 + 1)  # + header row
    page.get_by_role("button", name="Next page", exact=True).click()
    expect(page.get_by_role("row")).to_have_count(shown - 25 + 1)


def test_a_value_outside_the_range_is_saved_with_a_warning_on_the_field(page, live_server):  # noqa: F811
    ensure_roles()
    admin = make_admin("config-admin")
    authenticate(page, live_server, admin)
    open_setting(page, live_server, "base.list_page_size")
    save_value(page, "5")
    expect(page.get_by_text("outside the suggested range")).to_be_visible()
    assert Setting.objects.get(key="base.list_page_size").value == "5"
    assert AuditEvent.objects.get(action="setting.changed").detail["out_of_range"] is True


def test_a_security_setting_outside_the_range_warns_more_strongly(page, live_server):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, make_admin("config-admin"))
    open_setting(page, live_server, "base.session_idle_minutes")
    save_value(page, "600")
    warning = page.get_by_text("outside the suggested range")
    expect(warning).to_be_visible()
    expect(warning).to_contain_text("security")
    assert Setting.objects.get(key="base.session_idle_minutes").value == "600"


def test_an_impossible_value_is_refused_on_the_field(page, live_server):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, make_admin("config-admin"))
    open_setting(page, live_server, "base.list_page_size")
    save_value(page, "0")
    expect(page.get_by_role("alert")).to_be_visible()
    assert Setting.objects.get(key="base.list_page_size").value is None
    assert not AuditEvent.objects.filter(action="setting.changed")


def test_someone_without_the_permission_cannot_edit(page, live_server):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, make_user("plain-person"))
    row = Setting.objects.get(key="base.error_retention_days")
    page.goto(f"{live_server.url}/configuration/{row.pk}")
    expect(page.get_by_role("button", name="Edit", exact=True)).to_have_count(0)
    expect(page.get_by_role("textbox", name="Value", exact=True)).to_have_count(0)
    assert Setting.objects.get(pk=row.pk).value is None


def test_the_form_labels_the_range_as_suggested(page, live_server):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, make_admin("config-admin"))
    open_setting(page, live_server, "base.error_retention_days")
    expect(page.get_by_text("Suggested minimum")).to_be_visible()
    expect(page.get_by_text("Suggested maximum")).to_be_visible()
    expect(page.get_by_text("Lowest", exact=True)).to_have_count(0)
    expect(page.get_by_text("Highest", exact=True)).to_have_count(0)
