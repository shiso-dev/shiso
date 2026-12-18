"""The top bar does not move: every element keeps its x and width on every screen."""

from collections.abc import Iterator
from typing import Any

import pytest
from django.db import connections
from playwright.sync_api import Page, sync_playwright

from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import RequestsInFlight

pytestmark = [pytest.mark.e2e, committed]


@pytest.fixture
def page() -> Iterator[Page]:
    # Like the shared fixture, but with real scrollbars: headless Chromium hides them by default,
    # and a scrollbar that appears on long pages only is one thing that can move the bar.
    with sync_playwright() as runtime, RequestsInFlight() as flight:
        browser = runtime.chromium.launch(ignore_default_args=["--hide-scrollbars"])
        try:
            yield browser.new_page(viewport={"width": 1280, "height": 900})
        finally:
            browser.close()
            flight.wait_idle()
            connections.close_all()


# The logo, the entries inside the menu, then everything else directly in the bar.
MEASURE = """() => {
  const bar = document.querySelector('header');
  const box = (el) => { const r = el.getBoundingClientRect(); return [r.x, r.width]; };
  const out = {};
  [...bar.children].forEach((el, i) => {
    out['bar-' + i] = box(el);
    if (el.tagName === 'NAV')
      [...el.children].forEach((entry, j) => out['entry-' + j] = box(entry));
  });
  return out;
}"""


def test_top_bar_elements_keep_their_x_and_width_on_every_screen(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 1280, "height": 900})
    apps = page.context.request.get(live_server.url + "/api/v1/navigation?version=2").json()["apps"]
    reached: list[tuple[str, str | int]] = [(f"/environments/{ui_world['prod'].pk}", "record")]
    for app in apps:
        if app["key"] in ("more", "account", "base.menu_settings"):
            continue
        for item in app["items"]:
            reached.append((app["label"] + "|" + item["label"], len(app["items"])))
    measured: dict[str, dict[str, Any]] = {}
    scrolls = set()
    for target, kind in reached:
        if kind == "record":
            page.goto(live_server.url + target)
        else:
            app_label, item_label = target.split("|")
            page.goto(live_server.url + "/")
            settled(page)
            nav = page.get_by_role("navigation", name="Main menu")
            if kind == 1:
                nav.get_by_role("link", name=item_label).click()
            else:
                nav.get_by_role("button", name=app_label).click()
                page.get_by_role("menuitem", name=item_label).click()
        settled(page)
        scroll = page.evaluate("document.documentElement.scrollHeight > innerHeight")
        scrolls.add(scroll)
        measured[f"{page.url} (scrolls={scroll})"] = page.evaluate(MEASURE)
    assert scrolls == {True, False}, "needs one scrolling and one short page"
    first_url, first = next(iter(measured.items()))
    assert len(first) > 6
    moved = []
    for url, boxes in measured.items():
        assert boxes.keys() == first.keys(), (url, boxes.keys())
        for key, (x, width) in boxes.items():
            if abs(x - first[key][0]) > 0.5 or abs(width - first[key][1]) > 0.5:
                moved.append(
                    f"{key}: {first_url} x={first[key][0]:.1f} w={first[key][1]:.1f}"
                    f" -> {url} x={x:.1f} w={width:.1f}"
                )
    assert moved == [], "\n" + "\n".join(moved)
