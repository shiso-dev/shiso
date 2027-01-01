"""Every declared list shares its tools; calendar groups and the form frame work in Chromium."""

import base64
import functools
import gzip
import json
import threading
from datetime import date
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import expect

from base.tenancy.models import Client
from base.tests.outbox_helpers import committed
from base.view_engine.registry import declarations

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import axe, no_overflow
from .test_web_e2e import page as page
from .ui_gates import FIRST_SCREEN_JS_MAX
from .ui_select import select_button

pytestmark = [pytest.mark.e2e, committed]
ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / ".tmp/u5a"


def capture(page: Any, name: str) -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    for width in (1280, 320):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_function("() => document.documentElement.scrollWidth <= innerWidth")
        no_overflow(page, width)
        page.screenshot(path=str(ARTIFACTS / f"{name}-{width}.png"), full_page=True)
    page.set_viewport_size({"width": 1280, "height": 900})


def test_client_count_cells(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    Client.objects.create(name="Zero counts", slug="u5a-zero")
    page.goto(f"{live_server.url}/clients")
    expect(page.get_by_role("link", name="Acme Trading", exact=True)).to_be_visible()
    page.get_by_role("button", name="Rows per page", exact=True).click()
    page.get_by_role("spinbutton", name="Rows per page", exact=True).fill("1")
    page.get_by_role("spinbutton", name="Rows per page", exact=True).press("Enter")
    expect(page.locator("tbody tr")).to_have_count(1)
    page.get_by_role("button", name="Rows per page", exact=True).click()
    page.get_by_role("spinbutton", name="Rows per page", exact=True).fill("25")
    page.get_by_role("spinbutton", name="Rows per page", exact=True).press("Enter")
    expect(page.locator("tbody tr")).to_have_count(3)
    capture(page, "client-counts")
    rows = page.locator("tbody tr")
    for row in rows.all():
        for cell in row.locator("td").all()[2:4]:
            assert cell.inner_text().isdigit()
    zero = rows.filter(has=page.get_by_role("link", name="Zero counts", exact=True))
    assert zero.locator("td").nth(2).inner_text() == "0"
    assert zero.locator("td").nth(3).inner_text() == "0"


def test_every_declared_list_tools_and_panel_geometry(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    scripts = set()
    page.on(
        "request",
        lambda request: scripts.add(request.url) if request.resource_type == "script" else None,
    )
    sizes = {}
    for declaration in declarations().values():
        if declaration.model == "discovery.Resource":  # /resources opens Discovery (0127)
            continue
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto(live_server.url + declaration.route + "?view=list")
        expect(page.locator("tbody tr").first).to_be_visible()
        # every list has the header's way home; which menus it has is its app's
        expect(page.get_by_role("link", name="SHISO: All apps", exact=True)).to_be_visible()
        no_overflow(page, 1280)
        sizes[declaration.model] = sum(
            len(gzip.compress(page.request.get(url).body(), compresslevel=6, mtime=0))
            for url in scripts
        )
        scripts.clear()
        if len(declaration.list.children) >= 2:
            columns = page.get_by_role("button", name="Optional columns", exact=True)
            expect(columns).to_be_visible()
            columns.focus()
            page.keyboard.press("Enter")
            expect(page.get_by_role("dialog", name="Choose columns", exact=True)).to_be_visible()
            if declaration.route in {"/clients", "/projects"}:
                capture(page, f"columns-{declaration.route[1:]}")
            page.keyboard.press("Escape")
        for width in (1280, 320):
            page.set_viewport_size({"width": width, "height": 900})
            search = page.get_by_label("Search this list", exact=True)
            search.click()
            panel = page.get_by_role("dialog", name="Search options", exact=True)
            expect(panel).to_be_visible()
            expect(search).to_be_focused()
            expect(panel.get_by_role("region", name="Favourites", exact=True)).to_be_visible()
            expect(
                panel.get_by_role("button", name="Save current search", exact=True)
            ).to_be_visible()
            if not declaration.list.group_by:
                expect(panel.get_by_role("region", name="Group by", exact=True)).to_have_count(0)
            if declaration.route == "/clients":
                expect(
                    panel.get_by_role("region", name="Filters", exact=True)
                ).to_be_visible()  # Reference filter
            no_overflow(page, width)
            axe(page)
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(
                path=str(ARTIFACTS / f"panel-{declaration.route[1:]}-{width}.png"), full_page=True
            )
            page.keyboard.press("Escape")
            expect(page.get_by_label("Search this list", exact=True)).to_be_focused()
        scripts.clear()
    (ARTIFACTS / "javascript-bytes.json").write_text(json.dumps(sizes, indent=2))
    assert max(sizes.values()) < FIRST_SCREEN_JS_MAX, sizes


def test_client_favorites_and_requested_month(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/clients")
    page.get_by_role("button", name="Search options", exact=True).click()
    page.get_by_role("button", name="Save current search", exact=True).click()
    page.get_by_label("Favourite name", exact=True).fill("Client review")
    page.get_by_label("Share with everyone").check()
    capture(page, "favorites-clients")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_role("button", name="Client review", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    page.goto(f"{live_server.url}/operations")
    page.get_by_role("button", name="Search options", exact=True).click()
    page.get_by_role("button", name="Requested", exact=True).click()
    # The period is the shared Select, a button and a listbox, not a native select (decision 0130).
    period = select_button(page, "Requested period")
    expect(period).to_contain_text("Month")
    period.click()
    assert page.get_by_role("option").all_text_contents() == ["Day", "Week", "Month", "Year"]
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    group = page.get_by_role("button", expanded=False).filter(has_text=str(date.today().year)).first
    pager = page.get_by_role("group", name="List pages", exact=True)
    expect(pager.get_by_role("button", name="Next list page")).to_be_visible()
    expect(pager.get_by_role("button", name="Next list page")).to_have_attribute(
        "aria-disabled", "true"
    )
    expect(pager.get_by_role("button", name="Rows per page")).to_be_visible()
    assert (
        page.get_by_label("Search this list", exact=True).locator("..").bounding_box()["height"]
        <= 44
    )
    expect(group).to_be_visible()
    capture(page, "operations-requested-month")
    group.click()
    expect(page.locator("tbody tr")).to_have_count(3)
    capture(page, "operations-requested-expanded")
    axe(page)


def test_environment_frame_create_and_prototype(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/environments/{ui_world['envs'][0].pk}")
    title = page.get_by_role("heading", level=1)
    # The project is in the trail, not the title (decision 0120).
    expect(title).to_have_text(ui_world["envs"][0].name.split(" / ")[-1])
    # The related lists are tabs of the page (decision 0128).
    expect(page.get_by_role("tablist")).to_have_count(1)
    expect(page.get_by_role("tab")).to_have_text(
        ["Summary", "Incidents", "Code", "Operations", "Settings"]
    )
    # The type is a record field, not a badge by the title (decision 0130: "Environment type on
    # an environment" is a labelled field; mock-b/form.html has it as the Stage field).
    type_term = page.locator("dt", has_text="Environment type")
    expect(type_term.locator("xpath=following-sibling::dd[1]")).to_have_text("Staging")
    history = page.get_by_role("region", name="Record history", exact=True)
    assert history.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(255, 255, 255)"
    capture(page, "environment-form")
    page.set_viewport_size({"width": 320, "height": 900})
    assert title.locator("..").bounding_box()["width"] >= 250
    page.set_viewport_size({"width": 1280, "height": 900})
    axe(page)
    # The design prototype is not in the public tree; compare only where it exists.
    if (ROOT / "docs/design/prototype").exists():
        handler = functools.partial(SimpleHTTPRequestHandler, directory=str(ROOT))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for width in (1280, 320):
                page.goto(
                    f"http://127.0.0.1:{server.server_port}/docs/design/prototype/environment.html"
                )
                page.set_viewport_size({"width": width, "height": 900})
                prototype = ARTIFACTS / f"prototype-environment-{width}.png"
                page.screenshot(path=str(prototype), full_page=True)
                images = [ARTIFACTS / f"environment-form-{width}.png", prototype]
                source = '<body style="margin:0;display:flex;align-items:flex-start">' + "".join(
                    f'<img style="width:{width}px" src="data:image/png;base64,'
                    f'{base64.b64encode(path.read_bytes()).decode()}">'
                    for path in images
                )
                page.set_viewport_size({"width": width * 2, "height": 900})
                page.set_content(source)
                page.screenshot(
                    path=str(ARTIFACTS / f"compare-environment-{width}.png"), full_page=True
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
    page.goto(f"{live_server.url}/clients/new")
    expect(
        page.get_by_role("navigation", name="Breadcrumb").get_by_text("New", exact=True)
    ).to_be_visible()
    expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_visible()
    capture(page, "client-create")
    axe(page)
