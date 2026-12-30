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
from .test_u4a_e2e import ui_world as ui_world
from .test_u5c3a_e2e import found as found
from .test_u5c3a_e2e import open_discovery, tick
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
    way_out = "Give somebody else the permission to approve everywhere, or switch this off."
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


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_forms_tick_box_is_accent_and_stands_with_the_values(page, live_server, admin, scheme):  # noqa: F811
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{live_server.url}/configuration/{Setting.objects.get(key=KEY).pk}")
    edit(page)
    box = page.get_by_role("checkbox", name="Value", exact=True)
    accent = accent_of(page)
    assert box.evaluate("e => getComputedStyle(e).accentColor") == accent
    values = page.get_by_text("No", exact=True)  # the Default, read-only in the same column
    assert abs(box.bounding_box()["x"] - values.bounding_box()["x"]) <= 1


def accent_of(page: Page) -> str:  # noqa: F811
    return str(
        page.evaluate(
            """() => { const probe = document.body.appendChild(document.createElement("i"));
        probe.style.color = "var(--accent)";
        const colour = getComputedStyle(probe).color; probe.remove(); return colour; }"""
        )
    )


def test_a_lists_tick_box_has_the_accent_colour(page, live_server, found, ui_world):  # noqa: F811
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 1440, "height": 900})
    open_discovery(page, live_server)
    row = tick(page, "odoo-gamma")
    mark = row.locator("label span[aria-hidden='true']")
    assert mark.evaluate("e => getComputedStyle(e).backgroundColor") == accent_of(page)


# the box is measured, and pressed near its corners: a box that is clipped is not a target
TARGET = """e => { const r = e.getBoundingClientRect();
  const w = r.width, h = r.height;
  const at = [[1, h / 2], [w - 1, h / 2], [w / 2, 1], [w / 2, h - 1]];
  return { width: r.width, height: r.height,
    past: r.right - e.querySelector('svg').getBoundingClientRect().right,
    hit: at.every(([x, y]) => e.contains(document.elementFromPoint(r.left + x, r.top + y))) }; }"""


def is_a_target(icon, head: bool = False) -> None:
    expect(icon).to_be_visible(timeout=30000)  # the list may still load
    box = icon.evaluate(TARGET)
    assert box["height"] >= 24 and box["hit"], box
    if head:  # nothing past the icon: a head ends where its cells do (screen_rules.py)
        assert abs(box["past"]) <= 0.5, box
    else:
        assert box["width"] >= 24, box


@pytest.mark.parametrize("width", [1440, 375])
def test_the_help_icon_is_a_24_px_target_in_a_row_a_label_and_a_head(
    page,  # noqa: F811
    live_server,
    admin,
    width,
):
    page.set_viewport_size({"width": width, "height": 900})
    setting = Setting.objects.get(key=KEY)
    page.goto(f"{live_server.url}/configuration?search=someone+else")
    is_a_target(page.locator(f"button[aria-label='Help: {LABEL}']:visible").first)
    page.goto(f"{live_server.url}/configuration/{setting.pk}")
    is_a_target(page.get_by_role("button", name=f"Help: {LABEL}"))
    if width == 1440:  # a phone has no row of heads
        page.goto(f"{live_server.url}/environments?view=list")
        heads = page.locator("[role=columnheader] button[aria-label^='Help:']:visible")
        expect(heads.first).to_be_visible(timeout=30000)
        for head in heads.all():
            is_a_target(head, head=True)
