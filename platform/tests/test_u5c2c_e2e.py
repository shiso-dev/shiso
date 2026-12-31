"""U5c2c in the built browser app: the record form edits and creates in place, and the Add server
dialog."""

import re
from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, expect

from base.tenancy.models import Client, Environment, Project
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, viewport_bounds
from .test_u5c2a_e2e import servers as servers
from .test_web_e2e import axe
from .test_web_e2e import page as page
from .ui_select import select_button

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = Path(__file__).resolve().parents[2] / ".tmp/u5c2c"
WIDTHS = [1280]
TRANSPARENT = "rgba(0, 0, 0, 0)"


@pytest.fixture(autouse=True)
def browser_errors(page):
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def console(message):
        if message.type != "error" or "ViewTransition opt-in disabled" in message.text:
            return
        # The invalid-save journey deliberately submits one refused project.
        refused = "status of 400 (Bad Request)" in message.text and re.search(
            r"/api/v1/models/tenancy.project/[0-9]+$", message.location.get("url", "")
        )
        if not refused:
            errors.append(message.text)

    page.on("console", console)
    yield
    assert errors == []


def capture(page: Page, name: str, width: int) -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    viewport_bounds(page, width)
    axe(page)
    page.screenshot(path=str(ARTIFACTS / f"{name}-{width}.png"), full_page=True)


def style(locator: Locator, prop: str) -> str:
    return str(locator.evaluate(f"e => getComputedStyle(e).{prop}"))


def token(page: Page, name: str, prop: str = "background-color") -> str:
    """A design token resolved to the colour the browser paints, as a computed style."""
    probe = (
        "([n, p]) => { const e = document.createElement('i'); e.style.setProperty(p, `var(${n})`);"
        " document.body.append(e); const c = getComputedStyle(e).getPropertyValue(p);"
        " e.remove(); return c; }"
    )
    return str(page.evaluate(probe, [name, prop]))


def project_with_name(ui_world) -> Project:
    return Project.objects.get(name="Acme ERP")


def test_project_edits_in_place_and_a_breadcrumb_click_saves(page, live_server, ui_world):
    project = project_with_name(ui_world)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/{project.pk}")
    settled(page)
    labels_before = page.locator("main dt").all_text_contents()
    page.get_by_role("button", name="Edit", exact=True).click()
    name = page.get_by_role("textbox", name="Name", exact=True)
    expect(name).to_have_value("Acme ERP")
    # The same declared form, fields where they were: the read rows are still the rows.
    after = [label.rstrip(" *") for label in page.locator("main dt").all_text_contents()]
    assert after[: len(labels_before)] == [label.rstrip(" *") for label in labels_before]
    # Save stands in Edit's place from the start, off until something is changed.
    expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_disabled()
    name.fill("Acme ERP renamed")
    expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Discard changes", exact=True)).to_be_visible()
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        capture(page, "project-editing", width)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Projects", exact=True
    ).click()
    expect(page.get_by_role("link", name=re.compile("^Acme ERP renamed"))).to_be_visible()
    project.refresh_from_db()
    assert project.name == "Acme ERP renamed"


def test_new_project_from_the_list_is_the_record_form_not_a_dialog(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects?view=list")
    settled(page)
    page.get_by_role("button", name="New", exact=True).click()
    page.wait_for_url("**/projects/new")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_role("button", name="Edit", exact=True)).to_have_count(0)
    # A new record starts editable.
    expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Discard changes", exact=True)).to_be_visible()
    page.get_by_role("textbox", name="Name", exact=True).fill("In place project")
    combo = page.get_by_role("combobox", name="Client", exact=True)
    combo.fill("Ac")
    page.get_by_role("option", name="Acme Trading", exact=True).click()
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        capture(page, "project-new", width)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.keyboard.press("Control+s")
    page.wait_for_url(re.compile(r".*/projects/\d+(\?.*)?$"))
    created = Project.objects.get(name="In place project")
    assert created.client == Client.objects.get(slug="u4a-acme")
    expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    expect(page.get_by_text("Record created.").first).to_be_visible()


def test_environment_create_from_the_workspace_plus_presets_the_stage(page, live_server, ui_world):
    project = project_with_name(ui_world)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/{project.pk}?view=workspace")
    settled(page)
    page.get_by_role("button", name="Add a development environment", exact=True).click()
    page.wait_for_url("**/environments/new?**")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(select_button(page, "Environment type")).to_contain_text("Development")
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value("Acme ERP")
    page.get_by_role("textbox", name="Name", exact=True).fill("Acme ERP / Dev plus")
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.wait_for_url("**/projects/*?view=workspace&child=*")
    created = Environment.objects.get(name="Acme ERP / Dev plus")
    assert (created.project_id, created.kind) == (project.pk, "development")


def test_an_invalid_save_keeps_the_user_on_the_record(page, live_server, ui_world):
    page.emulate_media(reduced_motion="reduce")  # settled colours, not mid-transition ones
    project = project_with_name(ui_world)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/projects/{project.pk}")
    settled(page)
    page.get_by_role("button", name="Edit", exact=True).click()
    name = page.get_by_role("textbox", name="Name", exact=True)
    name.fill("")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(name).to_have_attribute("aria-invalid", "true")
    expect(page.get_by_role("alert").first).to_contain_text("may not be blank")
    # U6d (0122 amendment): an invalid field keeps its danger line at rest, with its message
    # beneath; there is no tint.
    page.evaluate("document.activeElement.blur()")  # a focused field shows the accent line
    page.wait_for_timeout(400)
    assert style(name, "borderBottomColor") == token(page, "--status-danger-text", "color")
    assert style(name, "backgroundColor") == TRANSPARENT
    # Leaving inside the app does not lose the form: the same refusal, and no navigation.
    page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Projects", exact=True
    ).click()
    expect(page.get_by_text("Review the highlighted fields.").first).to_be_visible()
    assert page.url.endswith(f"/projects/{project.pk}")
    project.refresh_from_db()
    assert project.name == "Acme ERP"
    page.get_by_role("button", name="Discard changes", exact=True).click()
    expect(page.get_by_role("heading", name="Acme ERP", level=1, exact=True)).to_be_visible()


def test_add_server_dialog_is_focused_unboxed_and_required_by_name(
    page, live_server, ui_world, servers
):
    page.emulate_media(reduced_motion="reduce")
    authenticate(page, live_server, ui_world["users"]["administrator"])
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{live_server.url}/hosts?view=card")
        settled(page)
        page.get_by_role("button", name="New", exact=True).click()
        dialog = page.get_by_role("dialog", name="Add server")
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role("button", name="Close", exact=True)).to_be_visible()
        assert "(required)" not in dialog.inner_text()
        expect(dialog.get_by_role("textbox", name="Name", exact=True)).to_be_focused()
        field = dialog.get_by_role("textbox", name="Name", exact=True)
        assert field.get_attribute("aria-required") == "true"
        assert field.get_attribute("required") is not None
        assert (
            style(dialog.locator("form label", has_text="Name"), "fontWeight") == "500"
        )  # mock-b .field>label
        nested = dialog.locator("form > div:first-child *").evaluate_all("""els => els.filter(e => {
          const s = getComputedStyle(e);
          const sides = ['Top', 'Right', 'Bottom', 'Left']
            .every(k => parseFloat(s['border' + k + 'Width']) > 0);
          return s.boxShadow !== 'none' || sides;
        }).map(e => e.tagName)""")
        assert nested == [], nested
        # The footer has the primary first, then Cancel.
        # (The icon-only "Help" tooltip buttons of design B's field labels have no text.)
        buttons = dialog.locator("form").get_by_role("button").all_text_contents()
        assert [b for b in buttons if b] == ["Create", "Cancel"], buttons
        capture(page, "add-server-dialog", width)
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
