"""The top bar does not move: the right side keeps its x and width on every screen, and the
whole bar does inside one app."""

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


# The switcher and the logo, then the right side; apart from them, the app's name and menus.
MEASURE = """() => {
  const box = (el) => { const r = el.getBoundingClientRect(); return [r.x, r.width]; };
  const nav = document.querySelector('header nav');
  const fixed = {}, own = {};
  let after = false;
  [...document.querySelector('header').children].forEach((el, i) => {
    if (el === nav) {
      after = true;
      [...el.children].forEach((entry, j) => own['entry-' + j] = box(entry));
    } else if (i < 2) fixed['left-' + i] = box(el);
    else if (after && el.getBoundingClientRect().width) fixed['right-' + el.tagName + i] = box(el);
    else if (!after) own['app-name'] = box(el);
  });
  // the right side is named from the end, which does not depend on the app name
  const out = {};
  Object.keys(fixed).forEach((k, i, all) =>
    out[i < 2 ? k : 'right-' + (all.length - i)] = fixed[k]);
  return { fixed: out, own };
}"""


def test_top_bar_elements_keep_their_x_and_width_on_every_screen(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 1280, "height": 900})
    apps = page.context.request.get(live_server.url + "/api/v1/navigation?version=2").json()["apps"]
    reached = [("record", f"/environments/{ui_world['prod'].pk}")]
    for app in apps:
        if app["key"] in ("account", "base.menu_settings"):
            continue
        reached += [(app["key"], item["route"]) for item in app["items"]]
    measured: dict[str, tuple[str, dict[str, Any]]] = {}
    scrolls = set()
    for key, route in reached:
        page.goto(live_server.url + route)
        settled(page)
        scroll = page.evaluate("document.documentElement.scrollHeight > innerHeight")
        scrolls.add(scroll)
        app = "base.menu_fleet" if key == "record" else key
        measured[f"{page.url} (scrolls={scroll})"] = (app, page.evaluate(MEASURE))
    assert scrolls == {True, False}, "needs one scrolling and one short page"
    assert all(len(boxes["fixed"]) > 5 for _, boxes in measured.values())
    first: dict[str, tuple[str, dict[str, Any]]] = {}
    moved = []
    for url, (app, boxes) in measured.items():
        for part, scope in (("fixed", ""), ("own", app)):
            seen_url, seen = first.setdefault(part + scope, (url, boxes[part]))
            assert boxes[part].keys() == seen.keys(), (url, boxes[part].keys())
            for name, (x, width) in boxes[part].items():
                if abs(x - seen[name][0]) > 0.5 or abs(width - seen[name][1]) > 0.5:
                    moved.append(
                        f"{name}: {seen_url} x={seen[name][0]:.1f} w={seen[name][1]:.1f}"
                        f" -> {url} x={x:.1f} w={width:.1f}"
                    )
    assert moved == [], "\n" + "\n".join(moved)
