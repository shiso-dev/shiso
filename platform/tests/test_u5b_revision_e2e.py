"""Owner-review geometry, workspace and shared-menu contracts in the built browser app."""

import re
from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, expect

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Environment
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, viewport_bounds
from .test_web_e2e import axe
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = Path(__file__).resolve().parents[2] / ".tmp/u5b"


def capture(page: Page, name: str, width: int) -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    viewport_bounds(page, width)
    axe(page)
    page.screenshot(path=str(ARTIFACTS / f"{name}-{width}.png"), full_page=True)


def test_workspace_filter_threshold_and_record_frame(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    single = Environment.objects.get(project__name="Beta ERP")
    route = f"{live_server.url}/projects/{single.project_id}?view=workspace"
    page.goto(route)
    settled(page)
    pane = page.get_by_role("complementary", name="Workspace items", exact=True)
    expect(pane.locator("li")).to_have_count(1)
    expect(page.get_by_label("Filter environments", exact=True)).to_have_count(0)
    Environment.objects.bulk_create(
        [
            Environment(
                project=single.project,
                client=single.client,
                name=f"Beta ERP / Extra {index}",
                kind="staging",
            )
            for index in range(8)
        ]
    )
    for width in (1280,):
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(route)
        settled(page)
        expect(pane.locator("li")).to_have_count(9)
        search = page.get_by_role("searchbox", name="Filter environments", exact=True)
        expect(search).to_have_attribute("placeholder", "Filter environments")
        assert (
            page.locator('label[for="workspace-filter"]').evaluate(
                "e => getComputedStyle(e).clipPath"
            )
            == "inset(50%)"
        )
        content = page.locator("[data-workspace-content]")
        expect(content.locator("[data-page-frame]")).to_have_count(1)
        gear = content.get_by_role("button", name="Record actions", exact=True)
        expect(gear).to_be_visible()
        expect(content.get_by_role("button", name="Edit", exact=True)).to_be_visible()
        capture(page, "revision-workspace", width)
        search.fill("Extra 7")
        expect(pane.locator("li")).to_have_count(1)
        expect(pane.get_by_role("link", name="Extra 7", exact=True)).to_be_visible()
        search.fill("no-such-environment")
        expect(pane.get_by_text("No items match this filter.", exact=True)).to_be_visible()


def filled_items(menu: Locator) -> list[str]:
    items: list[str] = menu.get_by_role("menuitem").evaluate_all("""items => items.flatMap(item => {
      const color = getComputedStyle(item).backgroundColor;
      return color === 'transparent' || color === 'rgba(0, 0, 0, 0)' ? [] : [item.textContent];
    })""")
    return items


def test_account_menu_scrolls_with_a_short_viewport(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 667, "height": 375})
    page.goto(f"{live_server.url}/preferences")
    settled(page)
    trigger = page.get_by_role("button", name="Account menu", exact=True)
    trigger.focus()
    trigger.click()
    menu = page.get_by_role("menu", name="Account menu", exact=True)
    expect(menu.get_by_role("menuitem", name="Preferences", exact=True)).to_be_focused()
    signout = menu.get_by_role("menuitem", name="Sign out", exact=True)
    signout.scroll_into_view_if_needed()
    box = signout.bounding_box()
    assert box and box["y"] >= 0 and box["y"] + box["height"] <= 375


@pytest.mark.parametrize("width", [1280, 375])
def test_shared_menus_settings_and_account_capture(page, live_server, ui_world, width):
    user = ui_world["users"]["administrator"]
    authenticate(page, live_server, user)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{live_server.url}/discovery")
    settled(page)
    # Desktop lights the Servers heading (Discovery is under it); a phone's switcher lists the
    # app's entries.
    trigger, name = ("Servers", "Servers") if width == 1280 else ("Fleet menu", "Fleet menu")
    page.get_by_role("button", name=trigger, exact=True).click()
    more = page.get_by_role("menu", name=name, exact=True)
    expect(more).to_be_visible()
    assert len(filled_items(more)) <= 1
    expect(more.get_by_role("menuitem", name="Preferences", exact=True)).to_have_count(0)
    expect(more.get_by_role("menuitem", name="People and access", exact=True)).to_have_count(0)
    current = more.get_by_role("menuitem", name="Discovery", exact=True)
    expect(current).to_have_attribute("aria-current", "page")
    page.mouse.move(2, 250)
    assert filled_items(more) == []
    assert more.get_by_role("menuitem").evaluate_all(
        "items => items.every(item => getComputedStyle(item).outlineStyle === 'none')"
    )
    assert current.evaluate("e => getComputedStyle(e, '::before').backgroundColor") not in {
        "rgba(0, 0, 0, 0)",
        "transparent",
    }
    more.get_by_role("menuitem", name="Servers", exact=True).hover()
    assert len(filled_items(more)) == 1
    boxes = [item.bounding_box() for item in more.get_by_role("menuitem").all()]
    assert all(
        box and following and following["y"] - box["y"] - box["height"] >= 3
        for box, following in zip(boxes, boxes[1:], strict=False)
    )
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Account menu", exact=True).click()
    account = page.get_by_role("menu", name="Account menu", exact=True)
    expect(account).to_be_visible()
    assert len(filled_items(account)) <= 1
    expect(page.get_by_role("heading", name="Your account", exact=True)).to_have_count(0)
    header = account.locator("..").locator("strong")
    expect(header).to_have_text(user.get_full_name() or user.username)
    expect(account.locator("..").locator("small")).to_have_text("Administrator")
    # At 375 the top bar has no room for the theme button, so its three choices sit in this menu
    # (U5r2b1, ede5285: "at 375 its choices are in the account menu"; ThemeMenu.tsx).
    themes = ["Light theme", "Dark theme", "System theme"] if width == 375 else []
    assert account.get_by_role("menuitem").all_text_contents() == [
        "Preferences",
        *themes,
        "Keyboard shortcuts?",
        "Sign out",
    ]
    expect(account.get_by_role("separator")).to_have_count(1)
    page.keyboard.press("Escape")
    page.goto(f"{live_server.url}/settings")
    expect(page).to_have_url(re.compile(r"/access$"))
    settled(page)
    # the title is the tab's own name
    expect(page.get_by_role("heading", name="People and access", exact=True)).to_be_visible()
    if width == 1280:
        tabs = page.get_by_role("tablist", name="Settings", exact=True)
        tab = tabs.get_by_role("tab", name="People and access", exact=True)
        expect(tab).to_have_attribute("aria-selected", "true")
    else:  # a narrow window has the names in a button's menu
        page.get_by_role("button", name="Settings pages", exact=True).click()
        item = page.get_by_role("menuitem", name="People and access", exact=True)
        expect(item).to_have_attribute("aria-current", "page")
        page.keyboard.press("Escape")
        expect(item).to_have_count(0)
    # Settings names itself once: the one-row title, with no breadcrumb row (decision 0122).
    expect(page.get_by_role("navigation", name="Breadcrumb")).to_have_count(0)
    capture(page, "settings", width)
    page.get_by_role("button", name="Account menu", exact=True).click()
    account = page.get_by_role("menu", name="Account menu", exact=True)
    # Settings is an app, not an entry of this menu
    expect(account.get_by_role("menuitem", name="Settings", exact=True)).to_have_count(0)
    assert len(filled_items(account)) <= 1
    capture(page, "account-menu", width)
    form = page.locator('form[action="/accounts/logout/"]')
    assert form.get_attribute("method").lower() == "post"
    assert form.locator('[name="csrfmiddlewaretoken"]').get_attribute("value")
    with page.expect_request(lambda request: request.url.endswith("/accounts/logout/")) as sent:
        account.get_by_role("menuitem", name="Sign out", exact=True).click()
    assert sent.value.method == "POST"
    assert "csrfmiddlewaretoken=" in (sent.value.post_data or "")
    expect(page.get_by_role("heading", name="Sign in to SHISO", exact=True)).to_be_visible()


def test_consultant_has_no_settings_menu_or_direct_settings_page(page, live_server, ui_world):
    consultant = User.objects.create(username="u5b-review-consultant")
    Grant.objects.create(
        user=consultant,
        role=Role.objects.get(key="functional_consultant"),
        project=ui_world["prod"].project,
    )
    authenticate(page, live_server, consultant)
    page.goto(f"{live_server.url}/attention")
    settled(page)
    page.get_by_role("button", name="Account menu", exact=True).click()
    account = page.get_by_role("menu", name="Account menu", exact=True)
    expect(account.get_by_role("menuitem", name="Settings", exact=True)).to_have_count(0)
    expect(account.get_by_role("menuitem", name="Preferences", exact=True)).to_be_visible()
    assert page.request.get(f"{live_server.url}/settings").status == 404
    assert page.request.get(f"{live_server.url}/access").status == 404
    page.keyboard.press("Escape")
    page.keyboard.press("Control+k")
    page.get_by_role("combobox", name="Search projects, servers and everything else").fill(
        "Preferences"
    )
    expect(page.get_by_role("option", name=re.compile("Preferences"))).to_be_visible()
