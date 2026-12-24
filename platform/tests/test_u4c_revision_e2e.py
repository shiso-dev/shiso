"""Owner revision: the search panel, typed builder, toasts and common form frame."""

import base64
import functools
import re
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Page, expect

from base.tenancy.models import Client
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import axe, no_overflow
from .test_web_e2e import page as page
from .ui_select import choose, select_button  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / ".tmp/u4c"


def screenshot(page: Page, name: str) -> None:
    for width in (1280, 320):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_function("() => document.documentElement.scrollWidth <= innerWidth")
        no_overflow(page, width)
        page.screenshot(path=str(ARTIFACTS / f"revision-{name}-{width}.png"), full_page=True)
    page.set_viewport_size({"width": 1280, "height": 900})


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_custom_search_panel_and_facets(page, live_server, ui_world, role):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"][role])
    page.goto(f"{live_server.url}/environments")
    search = page.get_by_label("Search this list", exact=True)
    expect(page.locator("tbody tr").first).to_be_visible()
    previous = page.get_by_role("button", name="Previous page", exact=True)
    expect(previous).to_have_attribute("aria-disabled", "true")
    # Decision 0122: the arrows are one outlined white group like the view switch; a disabled
    # arrow keeps the enabled fill with a faded icon, so it never looks selected (not
    # transparent, not darker on hover).
    background = "e => getComputedStyle(e).backgroundColor"
    next_page = page.get_by_role("button", name="Next page", exact=True)
    enabled_fill = next_page.evaluate(background)
    assert previous.evaluate(background) == enabled_fill
    # 0130: one disabled rule dims the whole button, not just its icon
    assert float(previous.evaluate("e => getComputedStyle(e).opacity")) < 1
    previous.hover()
    assert previous.evaluate(background) == enabled_fill
    screenshot(page, f"pager-first-{role}")
    next_page.click()
    expect(previous).to_have_attribute("aria-disabled", "false")
    screenshot(page, f"pager-middle-{role}")
    page.get_by_role("button", name="Search options", exact=True).click()
    panel = page.get_by_role("dialog", name="Search options", exact=True)
    for column in ("Filters", "Group by", "Favourites"):
        expect(panel.get_by_role("region", name=column, exact=True)).to_be_visible()
    staging = panel.get_by_role("button", name="Staging", exact=True)
    panel.get_by_role("button", name="Production", exact=True).focus()
    page.keyboard.press("ArrowDown")
    expect(staging).to_be_focused()
    axe(page)
    screenshot(page, f"search-panel-{role}")
    page.get_by_role("button", name="Add custom filter", exact=True).click()
    choose(page, "Field", "Type")
    choose(page, "Value", "Staging")
    screenshot(page, f"custom-builder-{role}")
    page.get_by_role("button", name="Apply filter", exact=True).click()
    page.keyboard.press("Escape")
    expect(search).to_be_focused()
    expect(page.get_by_text("1–25 of 28", exact=True)).to_be_visible()
    assert "domain" in parse_qs(urlsplit(page.url).query)
    screenshot(page, f"facets-{role}")
    search.focus()
    page.keyboard.press("Backspace")
    expect(page.get_by_role("button", name="Remove Custom filter", exact=True)).to_have_count(0)
    search.press_sequentially("Staging 00")
    choice = page.get_by_role("button", name="Search name for: Staging 00", exact=True)
    expect(choice).to_be_visible()
    choice.click()
    expect(page.get_by_text("1–1 of 1", exact=True)).to_be_visible()
    assert parse_qs(urlsplit(page.url).query)["search_field"] == ["name"]
    page.goto(f"{live_server.url}/operations")
    expect(page.locator("tbody tr").first).to_be_visible()
    search_box = page.get_by_label("Search this list", exact=True).bounding_box()
    pager = page.get_by_role("group", name="List pages", exact=True).bounding_box()
    assert abs(search_box["y"] - pager["y"]) < 16
    frame = page.get_by_role("region", name="Operations", exact=True)
    table = frame.get_by_role("grid")
    assert table.bounding_box()["width"] >= frame.bounding_box()["width"] - 2
    assert page.locator("tbody td").nth(1).locator("a").count() == 0
    screenshot(page, f"operations-toolbar-{role}")


def test_common_form_frame_and_prototype_comparison(page, live_server, ui_world):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    client = Client.objects.get(slug="u4a-acme")
    records = (
        ("client", "clients", client.pk, "Acme Trading"),
        # Under its project crumb the title drops the project's name (decision 0122).
        (
            "environment",
            "environments",
            ui_world["envs"][0].pk,
            ui_world["envs"][0].name.split(" / ")[-1],
        ),
        ("operation", "operations", ui_world["operations"][0].pk, None),
    )
    for kind, route, pk, title in records:
        page.goto(f"{live_server.url}/{route}")
        expect(page.locator("tbody tr").first).to_be_visible()
        # Enter from the list so the record pager is present for the control-row check.
        page.locator("tbody tr").filter(
            has=page.locator(f'a[href="/{route}/{pk}"]')
        ).first.get_by_role("link").first.click()
        heading = page.get_by_role("heading", level=1)
        expect(heading).to_be_visible()
        expect(heading).not_to_have_text("Loading record")
        if title:
            expect(heading).to_have_text(title)
        else:
            expect(heading).to_contain_text("on Acme ERP / Staging 00")
            expect(page.get_by_text("Summary", exact=True)).to_have_count(0)
        assert heading.locator("xpath=ancestor::div[contains(@class, 'sheet')]").count() > 0
        # A People table's own Name column is a column, not the title repeated (U6f).
        expect(
            page.locator("xpath=//main//*[text()='Name' and not(ancestor::table)]")
        ).to_have_count(0)
        expect(page.get_by_role("heading", name=kind.capitalize(), exact=True)).to_have_count(0)
        crumb = page.get_by_role("navigation", name="Breadcrumb").bounding_box()
        if kind != "environment":
            # An environment opens inside its project's workspace (0120), which has no pager.
            pager = page.get_by_role("group", name="Records in this list").bounding_box()
            assert abs(crumb["y"] - pager["y"]) < 20
        if kind == "client":
            expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="New project", exact=True)).to_be_visible()
            expect(page.get_by_role("link", name="1 Project", exact=True)).to_be_visible()
        axe(page)
        screenshot(page, f"form-{kind}")
        if kind == "operation":
            # history is never deleted, so there is no Delete
            page.get_by_role("button", name="Record actions", exact=True).click()
            expect(page.get_by_role("menuitem")).to_have_text(["Clear history"])
            page.keyboard.press("Escape")
        if kind in {"client", "environment"}:
            page.get_by_role("button", name="Record actions", exact=True).click()
            delete = page.get_by_role("menuitem", name="Delete", exact=True)
            expect(delete).to_have_attribute("aria-disabled", "true")
            assert delete.get_attribute("aria-describedby")
            expect(delete).to_contain_text("This " + kind)
            delete.focus()
            page.keyboard.press("Enter")
            expect(delete).to_be_visible()
            expect(page.get_by_role("dialog", name=re.compile("^Delete "))).to_have_count(0)
            screenshot(page, f"form-{kind}-gear")
            page.keyboard.press("Escape")
    # The design prototype is not in the public tree; compare only where it exists.
    if (ROOT / "docs/design/prototype").exists():
        handler = functools.partial(SimpleHTTPRequestHandler, directory=str(ROOT))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for kind, _, _, _ in records:
                for width in (1280, 320):
                    page.set_viewport_size({"width": width, "height": 900})
                    page.goto(
                        f"http://127.0.0.1:{server.server_port}/docs/design/prototype/{kind}.html"
                    )
                    page.screenshot(
                        path=str(ARTIFACTS / f"prototype-{kind}-{width}.png"), full_page=True
                    )
                    images = [
                        ARTIFACTS / f"{prefix}-{kind}-{width}.png"
                        for prefix in ("revision-form", "prototype")
                    ]
                    source = (
                        "<style>body{margin:0;display:flex;align-items:start}img{width:"
                        + str(width)
                        + "px}</style>"
                    )
                    source += "".join(
                        '<img src="data:image/png;base64,'
                        + base64.b64encode(path.read_bytes()).decode()
                        + '">'
                        for path in images
                    )
                    page.goto("about:blank")
                    page.set_viewport_size({"width": width * 2, "height": 900})
                    page.set_content(source)
                    page.screenshot(
                        path=str(ARTIFACTS / f"compare-{kind}-{width}.png"), full_page=True
                    )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
