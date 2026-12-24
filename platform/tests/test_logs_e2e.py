"""The Logs tab in a browser: lines at once, the shared search bar, layout that holds."""

import os
from typing import Any

import pytest

from base.tests.outbox_helpers import committed
from discovery.models import Resource
from monitoring.logs import transport
from monitoring.tests.test_logs import serve
from tests.test_u4a_e2e import authenticate
from tests.test_u4a_e2e import ui_world as ui_world
from tests.test_u5b_e2e import settled
from tests.test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]

TRACE = "ERROR acme odoo.http: boom\nTraceback (most recent call last):\n  File x\nKeyError: 'x'"
LINES = [
    {"at": 1797933600000, "severity": "info", "text": "INFO acme odoo.modules.loading: loading"},
    {"at": 1797933601000, "severity": "error", "text": TRACE},
    {
        "at": 1797933602000,
        "severity": "info",
        "text": "INFO werkzeug: " + "GET /web/very/long/path " * 30,
    },
]
WALK = os.environ.get("LOGS_WALK_DIR")


class Fake:
    def read(self, agent_id, request, by=None):
        if request.get("regex") == "(unclosed":
            return {"error": {"code": "regex_invalid", "message": "the regex does not compile"}}
        if request.get("text") == "refuse the range":
            return {"error": {"code": "range_too_large", "message": "at most 24h0m0s"}}
        if request.get("text") == "disguised":
            line = {"severity": "info", "text": "INFO user \u202egnp.exe\u200b signed in"}
            return {"reply": {"lines": [line]}}
        if request.get("text") == "far back":
            return {"reply": {"lines": [], "scan_limit_hit": True, "time_limit_hit": True}}
        return {"reply": {"lines": LINES, "cursor": "c1", "at_start": False}}


def the_search_text_is_in_no_address(page: Any) -> None:
    """Neither a request's address nor the page's own holds what a person searched for."""
    asked: list[Any] = []

    def note(request: Any) -> None:
        asked.append(request)

    page.on("request", note)
    box = page.get_by_role("combobox", name="Search this list")
    box.fill("needle-x")
    with page.expect_response("**/api/v1/monitoring/logs/") as answered:
        box.press("Enter")
    assert answered.value.status == 200
    with page.expect_download() as saved:
        page.get_by_role("button", name="Export", exact=True).click()
    assert saved.value.suggested_filename == "logs.txt"
    reads = [r for r in asked if "/monitoring/logs/" in r.url]
    assert len(reads) == 2 and all(r.post_data_json["text"] == "needle-x" for r in reads)
    assert not [r.url for r in asked if "needle-x" in r.url]
    assert "needle-x" not in page.evaluate("location.href + JSON.stringify(history.state)")
    page.remove_listener("request", note)


def a_refused_expression_is_said_at_the_search_field(page: Any) -> None:
    """The reason is at the field, the lines stay, and the corrected expression is searched."""
    box = page.get_by_role("combobox", name="Search this list")
    line = page.get_by_text("INFO acme odoo.modules.loading: loading")
    box.fill("(unclosed")
    page.get_by_role("button", name="Search regular expression for").click()
    reason = page.get_by_role("alert").filter(has_text="This regular expression is not valid")
    reason.wait_for()
    assert box.get_attribute("aria-invalid") == "true"
    assert line.is_visible()
    assert page.get_by_text("Could not load this page").count() == 0
    field, said = box.locator("xpath=ancestor::div[1]").bounding_box(), reason.bounding_box()
    assert abs(said["x"] - field["x"]) < 2  # under the field, in line with it
    assert 0 <= said["y"] - (field["y"] + field["height"]) < 16
    if WALK:
        for scheme in ("dark", "light"):
            page.emulate_media(color_scheme=scheme)
            page.locator(f"html[data-theme={scheme}]").wait_for()
            page.screenshot(path=f"{WALK}/search-error-1440-{scheme}.png", animations="disabled")
    box.fill("(closed)")
    with page.expect_response("**/api/v1/monitoring/logs/") as answered:
        box.press("Enter")
    assert answered.value.request.post_data_json["regex"] == "(closed)"
    reason.wait_for(state="detached")
    assert line.is_visible()


def a_refused_time_range_is_said_at_the_search_bar(page: Any, width: int) -> None:
    """The bar holds the time filter, so the reason is there and the lines stay."""
    box = page.get_by_role("combobox", name="Search this list")
    box.fill("refuse the range")
    box.press("Enter")
    reason = page.get_by_role("alert").filter(has_text="The time range is at most 24 hours")
    reason.wait_for()
    field, said = box.locator("xpath=ancestor::div[1]").bounding_box(), reason.bounding_box()
    assert 0 <= said["y"] - (field["y"] + field["height"]) < 16
    assert page.get_by_text("Could not load this page").count() == 0
    assert page.get_by_text("INFO acme odoo.modules.loading: loading").is_visible()
    if WALK:
        page.screenshot(path=f"{WALK}/range-error-{width}.png", animations="disabled")
    box.fill("")
    box.press("Enter")
    reason.wait_for(state="detached")


def hidden_characters_and_an_unfinished_search_are_said(page: Any) -> None:
    box = page.get_by_role("combobox", name="Search this list")
    for search, shown in (
        ("disguised", "INFO user \\u202egnp.exe\\u200b signed in"),
        ("far back", "Not every line was read."),
    ):
        box.fill(search)
        box.press("Enter")
        page.get_by_text(shown).wait_for()
        assert page.get_by_text("No lines match.").count() == 0
        if WALK:
            for scheme in ("dark", "light"):
                page.emulate_media(color_scheme=scheme)
                page.locator(f"html[data-theme={scheme}]").wait_for()
                name = search.replace(" ", "-")
                page.screenshot(path=f"{WALK}/{name}-1440-{scheme}.png", animations="disabled")
        box.fill("")
        box.press("Enter")
        page.get_by_text("INFO acme odoo.modules.loading: loading").wait_for()


def test_logs_tab_shows_lines_at_once_and_lays_out_cleanly(page, live_server, ui_world):
    env = ui_world["envs"][0]
    agent = serve(env)
    service = Resource.objects.get(host=agent.host, kind="runtime")
    old = transport.use(Fake())
    authenticate(page, live_server, ui_world["users"]["administrator"])
    try:
        for width in (1800, 1440, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            for name, route in (
                ("env", f"/environments/{env.pk}"),
                ("service", f"/hosts/{agent.host.pk}?view=workspace&child={service.pk}"),
            ):
                page.goto(f"{live_server.url}{route}")
                settled(page)
                page.get_by_role("tab", name="Logs").click()
                page.get_by_text("INFO acme odoo.modules.loading: loading").wait_for()
                assert page.locator("select").count() == 0
                assert page.get_by_role("combobox", name="Search this list").is_visible()
                assert page.locator("article details").count() == 1
                # default source and time are facets; the old "Showing" line is gone
                assert page.get_by_text("Time: last 24 hours").is_visible()
                assert page.get_by_text("Source: Odoo").is_visible()
                assert page.get_by_text("Showing ").count() == 0
                # the level is shown once: the line's own word, coloured, no severity column
                assert page.locator("[data-level='error']").first.inner_text() == "ERROR"
                # the search bar lines up with the lines below it
                box = page.get_by_role("combobox", name="Search this list").locator(
                    "xpath=ancestor::div[1]"
                )
                first = page.locator("ul > li > span").first
                assert abs(box.bounding_box()["x"] - first.bounding_box()["x"]) < 2
                # the time never wraps: its box is one text line tall
                times = page.locator("ul > li > span:first-child")
                for i in range(times.count()):
                    box = times.nth(i).bounding_box()
                    assert box["height"] < 24, box
                # lines wrap inside the page, never past it
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                if name == "env" and width == 1440:
                    the_search_text_is_in_no_address(page)
                    a_refused_expression_is_said_at_the_search_field(page)
                    hidden_characters_and_an_unfinished_search_are_said(page)
                if name == "env":
                    a_refused_time_range_is_said_at_the_search_bar(page, width)
                if WALK:
                    page.screenshot(path=f"{WALK}/{name}-{width}.png")
                    page.locator("summary").click()
                    page.screenshot(path=f"{WALK}/{name}-{width}-traceback.png")
                    page.get_by_role("button", name="Search options").click()
                    page.get_by_role("button", name="Add custom filter").click()
                    page.screenshot(path=f"{WALK}/{name}-{width}-filter.png")
                    page.keyboard.press("Escape")
    finally:
        transport.use(old)
