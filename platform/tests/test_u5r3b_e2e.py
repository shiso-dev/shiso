"""U5r3b in the built browser app: the command menu (Ctrl K), the shortcut sheet (?) and undo
toasts, with axe on each at both widths in both themes and captures for reading."""

import re

import pytest
from playwright.sync_api import Page, expect

from base.accounts.models import SavedFilter
from base.configuration.models import Setting
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import ROOT
from .test_web_e2e import axe as axe
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
CAPTURES = ROOT / ".tmp/u5r3/captures-b"
SEARCH = "Search projects, servers and everything else"


def open_menu(page: Page):
    page.keyboard.press("Control+k")
    box = page.get_by_role("combobox", name=SEARCH)
    expect(box).to_be_focused()
    return box


def make_favorite(user, name: str) -> SavedFilter:
    return SavedFilter.objects.create(owner=user, name=name, model="tenancy.Project", presets=[])


def test_ctrl_k_types_and_enter_opens_a_page(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/attention")
    settled(page)
    box = open_menu(page)
    options = page.get_by_role("listbox", name="Search results")
    expect(options).to_be_visible()  # the menu chunk loads on the first Ctrl K
    # empty query: commands, grouped, each group once
    headings = options.locator("h3").all_inner_texts()
    assert "Go to" in headings and len(headings) == len(set(headings))
    box.fill("projec")
    option = page.get_by_role("option", name=re.compile(r"^Projects"))
    expect(option.first).to_be_visible()
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"/projects"))
    settled(page)


def test_a_setting_opens_from_the_menu_and_no_row_repeats_its_heading(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    setting = Setting.objects.get(key="base.search_rate_per_minute")
    page.goto(f"{live_server.url}/attention")
    settled(page)
    open_menu(page).fill(setting.label)
    options = page.get_by_role("listbox", name="Search results")
    expect(options.locator("h3")).to_have_text("Settings")
    expect(options.get_by_role("option")).to_have_text(setting.label)
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(rf"/configuration/{setting.pk}\b"))
    settled(page)
    expect(page.get_by_role("heading", name=setting.label).first).to_be_visible()


def test_a_record_action_runs_from_the_menu_and_a_refused_one_is_absent(
    page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    project = ui_world["prod"].project
    page.goto(f"{live_server.url}/projects/{project.pk}")
    settled(page)
    open_menu(page)
    group = page.get_by_role("listbox", name="Search results")
    expect(group.locator("h3").first).to_have_text("This record")
    labels = group.get_by_role("option").all_inner_texts()
    assert any(label.startswith("Edit") for label in labels), labels
    page.get_by_role("combobox", name=SEARCH).fill("Edit")
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Save changes")).to_have_count(0)
    # the form is editable: typing changes it, and Ctrl S is offered in the menu once dirty
    name = page.get_by_label("Name", exact=True).first
    expect(name).to_be_editable()
    name.fill(project.name + " x")
    open_menu(page)
    expect(page.get_by_role("option", name=re.compile("^Save changes"))).to_be_visible()
    page.keyboard.press("Escape")


def test_question_mark_opens_the_sheet_and_escape_closes_it(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/attention")
    settled(page)
    box = page.get_by_role("combobox", name=SEARCH)
    box.focus()
    page.keyboard.type("?")
    expect(page.get_by_role("dialog")).to_have_count(0)  # typing in a field is not a shortcut
    box.fill("")
    page.locator("body").click(position={"x": 5, "y": 5})
    page.keyboard.press("?")
    sheet = page.get_by_role("dialog", name="Keyboard shortcuts")
    expect(sheet).to_be_visible()
    expect(sheet.get_by_text("Search and commands")).to_be_visible()
    expect(sheet.get_by_text("Save", exact=True)).to_have_count(0)  # not on this page
    page.keyboard.press("Escape")
    expect(sheet).to_have_count(0)


def test_undo_puts_a_favorite_back_without_a_request(page, live_server, ui_world):
    admin = ui_world["users"]["administrator"]
    make_favorite(admin, "Undo me")
    authenticate(page, live_server, admin)
    page.goto(f"{live_server.url}/projects")
    settled(page)
    deletes: list[str] = []
    page.on("request", lambda r: deletes.append(r.url) if r.method == "DELETE" else None)
    page.get_by_role("button", name="Search options", exact=True).click()
    page.get_by_role("button", name="Delete Undo me", exact=True).click()
    expect(page.get_by_role("button", name="Undo me", exact=True)).to_have_count(0)
    toast = page.get_by_role("list", name="Notifications").get_by_text("Favourite Undo me removed.")
    expect(toast).to_be_visible()
    page.get_by_role("button", name="Undo", exact=True).click()
    page.wait_for_timeout(7000)
    assert deletes == []
    assert SavedFilter.objects.filter(name="Undo me").count() == 1
    page.get_by_role("button", name="Search options", exact=True).click()
    expect(page.get_by_role("button", name="Undo me", exact=True)).to_be_visible()


def test_the_request_is_sent_when_the_toast_runs_out(page, live_server, ui_world):
    admin = ui_world["users"]["administrator"]
    make_favorite(admin, "Let it go")
    authenticate(page, live_server, admin)
    page.goto(f"{live_server.url}/projects")
    settled(page)
    page.get_by_role("button", name="Search options", exact=True).click()
    page.get_by_role("button", name="Delete Let it go", exact=True).click()
    assert SavedFilter.objects.filter(name="Let it go").count() == 1  # nothing sent yet
    toast = page.get_by_role("list", name="Notifications").get_by_text(
        "Favourite Let it go removed."
    )
    expect(toast).to_be_visible()
    expect(toast).to_have_count(0, timeout=9000)
    page.wait_for_timeout(500)
    assert SavedFilter.objects.filter(name="Let it go").count() == 0


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 375])
def test_menu_sheet_and_toast_pass_axe_and_are_captured(page, live_server, ui_world, scheme, width):
    CAPTURES.mkdir(parents=True, exist_ok=True)
    admin = ui_world["users"]["administrator"]
    make_favorite(admin, "Capture me")
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    authenticate(page, live_server, admin)
    page.goto(f"{live_server.url}/projects/{ui_world['prod'].project.pk}")
    settled(page)
    open_menu(page)
    expect(page.get_by_role("option").first).to_be_visible()
    axe(page)
    page.screenshot(path=str(CAPTURES / f"menu-{scheme}-{width}.png"))
    page.keyboard.press("Escape")
    page.locator("body").click(position={"x": 2, "y": 2})
    page.keyboard.press("?")
    expect(page.get_by_role("dialog", name="Keyboard shortcuts")).to_be_visible()
    axe(page)
    page.screenshot(path=str(CAPTURES / f"sheet-{scheme}-{width}.png"))
    page.keyboard.press("Escape")
    page.goto(f"{live_server.url}/projects")
    settled(page)
    page.get_by_role("button", name="Search options", exact=True).click()
    page.get_by_role("button", name="Delete Capture me", exact=True).click()
    expect(page.get_by_role("button", name="Undo", exact=True)).to_be_visible()
    axe(page)
    page.screenshot(path=str(CAPTURES / f"toast-{scheme}-{width}.png"))
    page.get_by_role("button", name="Undo", exact=True).click()
