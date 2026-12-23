"""Real list grouping, keyboard navigation and role trimming on the built shell."""

import csv
import gzip
import io
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
from playwright.sync_api import expect

from base.accounts.models import SavedFilter
from base.tests.model_urls import model_url
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import axe, no_overflow
from .test_web_e2e import page as page
from .ui_gates import FIRST_SCREEN_JS_MAX

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = Path(__file__).resolve().parents[2] / ".tmp/u4c"


def capture_control(page: Any, name: str) -> None:
    for width in (1280, 320):
        page.set_viewport_size({"width": width, "height": 900})
        # Anchored popovers reposition on the next ResizeObserver frame.
        page.wait_for_function("() => document.documentElement.scrollWidth <= window.innerWidth")
        no_overflow(page, width)
        page.screenshot(path=str(ARTIFACTS / f"{name}-{width}.png"), full_page=True)
        bounds = page.get_by_role("dialog").evaluate("""e => ({
            bottom: e.getBoundingClientRect().bottom,
            parentBottom: e.parentElement.getBoundingClientRect().bottom,
            max: getComputedStyle(e).maxBlockSize,
            available: getComputedStyle(e).getPropertyValue('--available-height'),
            parentStyle: e.parentElement.getAttribute('style')
        })""")
        assert bounds["bottom"] <= bounds["parentBottom"] + 1, bounds
    # Phone widths stack list rows without column headers (U5b); later checks need desktop.
    page.set_viewport_size({"width": 1280, "height": 900})


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
@pytest.mark.parametrize("model", ["environments", "operations"])
def test_grouped_list_journey(page, live_server, ui_world, role, model):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"][role])
    scripts: set[str] = set()
    page.on(
        "request",
        lambda request: scripts.add(request.url) if request.resource_type == "script" else None,
    )
    page.goto(f"{live_server.url}/{model}")
    trigger = page.get_by_role("button", name="Search options", exact=True)
    expect(trigger).to_be_visible()
    expect(page.locator("tbody tr").first).to_be_visible()
    sizes = {
        url.split("/static/")[-1]: len(
            gzip.compress(page.request.get(url).body(), compresslevel=6, mtime=0)
        )
        for url in scripts
    }
    assert sum(sizes.values()) <= FIRST_SCREEN_JS_MAX
    assert not any(
        any(
            name in url
            for name in (
                "GroupedList",
                "SearchPanel",
                "SavedFilters",
                "ColumnChooser",
                "export-csv",
            )
        )
        for url in scripts
    )
    (ARTIFACTS / f"javascript-{model}-{role}.json").write_text(
        json.dumps(
            {
                "gzip_bytes": sum(sizes.values()),
                "scripts": sizes,
            },
            indent=2,
        )
    )
    trigger.focus()
    page.keyboard.press("Enter")
    option = page.get_by_role(
        "button", name="Kind" if model == "environments" else "Status", exact=True
    )
    expect(option).to_be_visible()
    if model == "environments":
        expect(page.get_by_role("button", name="Client", exact=True)).to_have_count(1)
    axe(page)
    page.screenshot(path=str(ARTIFACTS / f"group-menu-{model}-{role}.png"), full_page=True)
    option.focus()
    page.keyboard.press("Enter")
    key = "kind" if model == "environments" else "status"
    page.keyboard.press("Escape")
    expect(page).to_have_url(f"{live_server.url}/{model}?group_by={key}")
    data = page.request.get(f"{live_server.url}{model_url(model)}?group_by={key}").json()
    group = next((g for g in data["groups"] if g["value"] == "staging"), data["groups"][0])
    heading = page.get_by_role("button", name=f"{group['label']} ({group['count']})", exact=True)
    expect(heading).to_have_attribute("aria-expanded", "false")
    expect(page.locator("tbody tr")).to_have_count(0)
    heading.focus()
    page.keyboard.press("Enter")
    expect(page.locator("tbody tr").first).to_be_visible()
    assert "expanded=" in page.url
    expanded_url = page.url
    page.reload()
    expect(heading).to_have_attribute("aria-expanded", "true")

    expect(page.locator("tbody tr").first).to_be_visible()
    if role != "administrator":
        assert "Beta" not in page.locator("main").inner_text()
    axe(page)
    for width in (1280, 320):
        no_overflow(page, width)
        page.screenshot(path=str(ARTIFACTS / f"groups-{model}-{role}-{width}.png"), full_page=True)
    page.set_viewport_size({"width": 1280, "height": 900})
    if model == "environments":
        page.get_by_role("button", name="Next page", exact=True).click()
        expect(page.get_by_text("26–28 of 28", exact=True)).to_be_visible()
        expanded_url = page.url
    page.locator("tbody tr").first.get_by_role("link").first.click()
    if model == "environments":  # an environment opens in its project's workspace: no pager (0120)
        crumbs = page.get_by_role("navigation", name="Breadcrumb")
        expect(crumbs.get_by_role("link", name="Acme ERP", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Next record", exact=True)).to_have_count(0)
        page.go_back()
    else:
        expect(page.get_by_role("button", name="Next record", exact=True)).to_be_visible()
        page.get_by_role("navigation", name="Breadcrumb").get_by_role("link").last.click()
    assert unquote(page.url) == unquote(expanded_url)
    expect(heading).to_have_attribute("aria-expanded", "true")


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
@pytest.mark.parametrize("model", ["environments", "operations"])
def test_saved_columns_export_journey(page, live_server, ui_world, role, model):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    model_key = "tenancy.Environment" if model == "environments" else "operations.Operation"
    preset = "staging" if model == "environments" else "waiting_for_approval"
    SavedFilter.objects.create(
        owner=ui_world["users"]["administrator"],
        name="Shared work",
        model=model_key,
        shared=True,
        presets=[preset],
    )
    authenticate(page, live_server, ui_world["users"][role])
    page.goto(f"{live_server.url}/{model}")
    saved = page.get_by_role("button", name="Search options", exact=True)
    saved.focus()
    page.keyboard.press("Enter")
    shared = page.get_by_role("button", name="Shared work", exact=True)
    expect(shared).to_be_visible()
    if role != "administrator":
        expect(page.get_by_role("button", name="Rename Shared work", exact=True)).to_have_count(0)
    shared.focus()
    page.keyboard.press("Enter")
    # Closing the panel pops its Back layer first, so the route changes a moment after the key.
    expect(page).to_have_url(re.compile(rf"(?=.*filter={preset})(?=.*favorite=Shared)"))
    expect(
        page.get_by_text("1–25 of 28" if model == "environments" else "1–3 of 3", exact=True)
    ).to_be_visible()
    saved.click()
    page.get_by_role("button", name="Save current search", exact=True).click()
    page.get_by_label("Favourite name", exact=True).fill("My saved work")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_role("button", name="My saved work", exact=True)).to_be_visible()
    page.get_by_role("button", name="Rename My saved work", exact=True).click()
    page.get_by_label("New favourite name", exact=True).fill("My renamed work")
    page.get_by_role("button", name="Rename", exact=True).click()
    expect(page.get_by_role("button", name="My renamed work", exact=True)).to_be_visible()
    if role == "administrator":
        page.get_by_role("button", name="Save current search", exact=True).click()
        page.get_by_label("Favourite name", exact=True).fill("Team work")
        page.get_by_label("Share with everyone", exact=True).check()
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_role("button", name="Team work", exact=True)).to_be_visible()
    axe(page)
    capture_control(page, f"saved-filters-{model}-{role}")
    page.keyboard.press("Escape")
    expect(page.get_by_label("Search this list", exact=True)).to_be_focused()
    page.set_viewport_size({"width": 1280, "height": 900})
    chooser = page.get_by_role("button", name="Optional columns", exact=True)
    chooser.focus()
    expect(chooser).to_be_focused()
    page.keyboard.press("Enter")
    column = "Project" if model == "environments" else "Requested"
    checkbox = page.get_by_role("checkbox", name=column, exact=True)
    expect(checkbox).to_be_checked()
    checkbox.focus()
    page.keyboard.press("Space")
    expect(checkbox).not_to_be_checked()
    axe(page)
    capture_control(page, f"column-chooser-{model}-{role}")
    page.keyboard.press("Escape")
    expect(chooser).to_be_focused()
    page.reload()
    expect(page.get_by_role("button", name="List actions", exact=True)).to_be_visible()
    expect(page.locator("tbody tr").first).to_be_visible()
    expect(
        page.get_by_role("columnheader", name=re.compile(f"^{column}( Resize |$)"))
    ).to_have_count(0)
    page.get_by_role("button", name="List actions", exact=True).click()
    page.screenshot(path=str(ARTIFACTS / f"list-gear-{model}-{role}.png"), full_page=True)
    with page.expect_download() as downloaded:
        export = page.get_by_role("menuitem", name="Export all matching rows", exact=True)
        export.focus()
        page.keyboard.press("Enter")
    content = Path(downloaded.value.path()).read_bytes()
    (ARTIFACTS / f"export-{model}-{role}.csv").write_bytes(content)
    assert content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
    assert column not in rows[0]
    assert len(rows) == (29 if model == "environments" else 4)
    if role != "administrator":
        assert "Beta" not in str(rows)
    expect(
        page.get_by_role("list", name="Notifications").get_by_text(
            "CSV export downloaded.", exact=True
        )
    ).to_be_visible()
    axe(page)
    page.screenshot(path=str(ARTIFACTS / f"export-{model}-{role}.png"), full_page=True)
    chooser.click()
    page.get_by_role("button", name="Reset columns", exact=True).click()
    expect(page.get_by_role("checkbox", name=column, exact=True)).to_be_checked()
    page.keyboard.press("Escape")
    expect(
        page.get_by_role("columnheader", name=re.compile(f"^{column}( Resize |$)"))
    ).to_be_visible()
    saved.click()
    page.get_by_role("button", name="Delete My renamed work", exact=True).click()
    expect(page.get_by_role("button", name="My renamed work", exact=True)).to_have_count(0)
    page.keyboard.press("Escape")
