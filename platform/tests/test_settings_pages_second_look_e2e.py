"""The settings pages after their second user review, in a real browser."""

import pytest
from playwright.sync_api import expect

from base.configuration import services
from base.configuration.models import Setting
from base.configuration.values import forget
from base.tenancy.models import Client
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]

HELP = "button[aria-label='Help: Fetches at once for one client']"


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


def test_a_tap_opens_the_help_of_a_field_on_a_phone(page, live_server):  # noqa: F811
    ensure_roles()
    context = page.context.browser.new_context(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    phone = context.new_page()
    authenticate(phone, live_server, make_admin("phone-help"))
    phone.goto(f"{live_server.url}/settings/code")
    icon = phone.locator(HELP)
    expect(icon).to_be_visible()
    icon.evaluate("e => e.scrollIntoView({block: 'center'})")
    phone.wait_for_timeout(500)  # the scroll's own events are over before the finger comes
    icon.tap()
    phone.wait_for_timeout(1000)  # it stays
    tip = phone.get_by_role("tooltip")
    expect(tip).to_be_visible()
    box = tip.bounding_box()
    assert box["x"] >= 0 and box["y"] >= 0
    assert box["x"] + box["width"] <= 390 and box["y"] + box["height"] <= 844
    context.close()


@pytest.mark.parametrize("width", [360, 390, 1280])
def test_one_line_is_kept_under_each_field(page, live_server, width):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, make_admin("one-line"))
    page.set_viewport_size({"width": width, "height": 800})
    for section in ("code", "backups"):
        page.goto(f"{live_server.url}/settings/{section}")
        expect(page.locator("[data-room]").first).to_be_visible()
        # each field: the box and one line, not the two a long amber sentence would take
        over = page.eval_on_selector_all(
            "[data-room]",
            """all => all.map(e => e.getBoundingClientRect().height
                - parseFloat(getComputedStyle(e).minHeight))""",
        )
        assert over and max(over) < 8, (section, over)


def test_different_for_starts_where_the_values_above_start(page, live_server):  # noqa: F811
    ensure_roles()
    admin = make_admin("column")
    client = Client.objects.create(name="Acme", slug="acme")
    services.change_own(admin, Setting.objects.get(key="backup.upload_limit"), client, "500")
    authenticate(page, live_server, admin)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{live_server.url}/settings/backups")
    value = page.get_by_role("textbox").first
    setting = page.get_by_role("listitem").filter(has_text="Acme").locator("> span").last
    expect(setting).to_be_visible()
    # a text box draws its own padding inside the column
    column = value.evaluate("e => e.closest('dd').getBoundingClientRect().left")
    assert abs(setting.bounding_box()["x"] - column) <= 1
