"""The Configuration screen in a real browser: help at each setting, the input its kind asks for,
the warning, and the Approvals tab for the person who asked (DECISIONS 66)."""

import pytest
from playwright.sync_api import Page, expect

from base.accounts import action_reasons
from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.operations_helpers import client_target
from base.tests.outbox_helpers import committed
from fleet.tests.operations_helpers import create

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]

KEY = "fleet.approver_must_differ"
LABEL = "The approver must be someone else"


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


@pytest.fixture
def admin(page, live_server):  # noqa: F811
    ensure_roles()
    user = make_admin("sethelp-admin")
    authenticate(page, live_server, user)
    return user


def edit(page: Page) -> None:  # noqa: F811
    page.get_by_role("button", name="Edit", exact=True).click()


def save(page: Page) -> None:  # noqa: F811
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()


@pytest.mark.parametrize("width", [1440, 375])
def test_a_yes_or_no_setting_is_a_tick_box_with_its_help(page, live_server, admin, width):  # noqa: F811
    page.set_viewport_size({"width": width, "height": 900})
    setting = Setting.objects.get(key=KEY)
    page.goto(f"{live_server.url}/configuration?search=someone+else")
    page.get_by_role("button", name=f"Help: {LABEL}").click()
    expect(page.get_by_role("tooltip")).to_have_text(setting.help)
    assert page.url.endswith("someone+else")  # the "?" does not open the row

    page.goto(f"{live_server.url}/configuration/{setting.pk}")
    page.get_by_role("button", name=f"Help: {LABEL}").focus()
    expect(page.get_by_role("tooltip")).to_have_text(setting.help)
    edit(page)
    box = page.get_by_role("checkbox", name="Value", exact=True)
    expect(box).not_to_be_checked()
    box.press("Space")  # by keyboard
    save(page)
    assert Setting.objects.get(key=KEY).value == "true"
    way_out = "Give somebody else the permission to approve, or switch this off."
    expect(page.get_by_text(way_out)).to_be_visible()
    expect(page.get_by_text("Yes", exact=True)).to_be_visible()
    edit(page)
    box.click()  # by mouse
    save(page)
    assert Setting.objects.get(key=KEY).value == "false"
    expect(page.get_by_text("Give somebody else the permission")).to_have_count(0)


def test_a_choice_setting_is_a_dropdown(page, live_server, admin):  # noqa: F811
    setting = Setting.objects.create(
        key="base.sethelp_choice",
        label="Which one",
        help="Which one counts.",
        type="choice",
        default="a",
        choices=[["a", "First"], ["b", "Second"]],
    )
    page.goto(f"{live_server.url}/configuration/{setting.pk}")
    expect(page.get_by_text("First", exact=True)).to_have_count(2)  # value and default
    edit(page)
    page.get_by_role("button", name="Value").click()
    page.get_by_role("option", name="Second").click()
    save(page)
    expect(page.get_by_text("Second", exact=True)).to_be_visible()
    assert Setting.objects.get(pk=setting.pk).value == "b"


def test_the_approvals_tab_tells_the_requester_who_can_help(page, live_server, admin, world):  # noqa: F811
    operation = create(admin, [client_target(world.a)], "k")
    Setting.objects.filter(key=KEY).update(value="true")
    forget()
    page.goto(f"{live_server.url}/operations/{operation.pk}")
    tab = page.get_by_role("tab", name="Approvals")
    tab.click()
    expect(
        page.get_by_role("tabpanel").get_by_text(action_reasons.SELF_APPROVAL_NOBODY)
    ).to_be_visible()
    make_admin("second")
    page.reload()
    tab.click()
    expect(page.get_by_role("tabpanel").get_by_text(action_reasons.SELF_APPROVAL)).to_be_visible()
