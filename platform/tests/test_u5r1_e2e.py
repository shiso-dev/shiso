"""U5r1 in the built browser app: design B tokens, fonts, icons, every button and field state on
the components page, in both themes, with the new owner-rule gates (decision 0130)."""

import functools
import re
import subprocess
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, expect

from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, ui_gates, viewport_bounds
from .test_u5c3a_e2e import dialog, open_discovery, tick
from .test_u5c3a_e2e import found as found
from .test_web_e2e import ROOT
from .test_web_e2e import axe as axe
from .test_web_e2e import page as page
from .ui_gates import button_state_failures, force
from .ui_select import choose, select_button

pytestmark = [pytest.mark.e2e, committed]


@pytest.fixture(autouse=True)
def browser_errors(page):
    """As the other browser tests: no page error or console error. A request the test itself
    blocks is the one thing the browser reports that is not the app's error."""
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "console",
        lambda message: (
            errors.append(message.text)
            if message.type == "error"
            and "ViewTransition opt-in disabled" not in message.text
            and "net::ERR_CONNECTION_FAILED" not in message.text
            else None
        ),
    )
    yield
    assert errors == []


ARTIFACTS = Path(__file__).resolve().parents[2] / ".tmp/u5r1"
WIDTHS = [1280, 375]
SCHEMES = ["light", "dark"]
COMPONENTS = "/design/components"
TYPES = ["primary", "secondary", "ghost", "danger", "danger-soft", "link"]
MOCK_ICONS = [
    "radar", "download", "shield-off", "trash-2", "circle-x",
    "triangle-alert", "moon", "component", "check",
]  # fmt: skip
ICONS_MJS = """
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import * as lucide from "lucide-react";
const out = {};
for (const name of process.argv.slice(2)) {
  const pascal = name.split("-").map((p) => p[0].toUpperCase() + p.slice(1)).join("");
  const props = { size: 16, strokeWidth: 1.75 };
  if (lucide[pascal]) out[name] = renderToStaticMarkup(createElement(lucide[pascal], props));
}
console.log(JSON.stringify(out));
"""


def pin_states(page: Page) -> None:
    """The components page's Hover column shows hover and its Focus column shows focus-visible."""
    force(page, '[data-column="hover"] button', "hover")
    force(page, '[data-column="focus"] button', "focus-visible")
    force(page, '[data-force="focus"] input, [data-force="focus"] select', "focus")


def open_components(page: Page, live_server: Any, width: int, scheme: str) -> None:
    page.emulate_media(color_scheme=scheme)  # type: ignore[arg-type]
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(live_server.url + COMPONENTS)
    settled(page)


def toast(page: Page):
    return page.get_by_role("list", name="Notifications").get_by_text("Preferences saved.")


def gates(page: Page, name: str, route: str, width: int) -> None:
    failures: list[str] = []
    ui_gates(page, name, route, width, failures)
    assert failures == [], "\n".join(failures)


def target_size(page: Page) -> None:
    """axe's target-size rule on its own, so a phone page names every control under 24px."""
    page.evaluate((ROOT / "web/node_modules/axe-core/axe.min.js").read_text() + "; undefined")
    result = page.evaluate("""async () => (await axe.run(document, {
      runOnly: { type: 'rule', values: ['target-size'] }
    })).violations.map(v => v.nodes.map(n => n.target.join(' ')))""")
    assert result == []


# --- the components page -------------------------------------------------------------------------


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
def test_components_page_in_both_themes_at_both_widths(
    page, live_server, ui_world, browser_errors, width, scheme
):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    open_components(page, live_server, width, scheme)
    expect(page.locator("html")).to_have_attribute("data-theme", scheme)
    # every button type in every state, drawn by the real component
    for kind in TYPES:
        for column in ("default", "hover", "focus", "disabled", "loading", "done"):
            cell = page.locator(f'[data-column="{column}"] button[data-kind="{kind}"]')
            expect(cell).to_have_count(1)
    assert page.locator('[data-column="loading"] button[data-loading]').count() == 6
    assert page.locator('[data-column="done"] button[data-done]').count() == 6
    # every field state and combination of the mock, with the mandatory dot on its label
    assert page.locator("main label[data-required]").count() == 4
    assert page.locator('main [data-state="error"]').count() == 2
    assert page.locator('main [data-state="issue"]').count() == 3
    pin_states(page)
    axe(page)  # includes colour contrast in this theme
    if width < 720:
        target_size(page)
    viewport_bounds(page, width)
    gates(page, f"components [{scheme}]", COMPONENTS, width)
    assert button_state_failures(page) == []
    page.screenshot(path=str(ARTIFACTS / f"components-{scheme}-{width}.png"), full_page=True)


def lucide_shim() -> str:
    """A stand-in for the lucide script the mock loads from the internet: the same icons, drawn
    by the lucide-react package SHISO bundles."""
    script = ROOT / "web/.keep-icons.mjs"
    script.write_text(ICONS_MJS)
    try:
        out = subprocess.run(
            ["node", str(script), *MOCK_ICONS],
            cwd=ROOT / "web",
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    finally:
        script.unlink()
    return (
        f"const ICONS = {out};"
        "window.lucide = { createIcons() { document.querySelectorAll('i[data-lucide]').forEach("
        "i => { if (ICONS[i.dataset.lucide]) i.outerHTML = ICONS[i.dataset.lucide]; }); } };"
    )


@pytest.mark.skipif(
    not (ROOT / "docs/design/mock-b").exists(), reason="design mocks are not in this tree"
)
def test_the_mock_beside_the_page(page, ui_world, live_server):
    """The approved mock is captured at the same widths, to look at next to the app's page."""
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(SimpleHTTPRequestHandler, directory=str(ROOT))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # The mock loads fonts and icons from the internet; the capture serves its fonts from
        # the bundled files and leaves the icons out when they cannot load.
        page.route(
            re.compile(r"https://fonts\.googleapis\.com/.*"),
            lambda route: route.fulfill(
                content_type="text/css",
                body="".join(
                    f'@font-face{{font-family:"IBM Plex {fam}";font-weight:{w};src:url('
                    f"http://127.0.0.1:{server.server_port}/web/src/tokens/fonts/"
                    f"ibm-plex-{fam.lower()}-latin-{w}-normal.woff2)}}"
                    for fam, weights in (("Sans", (400, 500, 600)), ("Mono", (400, 500)))
                    for w in weights
                ),
            ),
        )
        page.route(
            re.compile(r"https://unpkg.com/.*"),
            lambda route: route.fulfill(content_type="text/javascript", body=lucide_shim()),
        )
        for width in WIDTHS:
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(f"http://127.0.0.1:{server.server_port}/docs/design/mock-b/components.html")
            page.wait_for_timeout(400)
            page.screenshot(path=str(ARTIFACTS / f"components-mock-{width}.png"), full_page=True)
    finally:
        server.shutdown()


# --- the new gates on the components page, and that each one can fail ---------------------------


def test_every_button_type_shares_the_focus_ring(page, live_server, ui_world, browser_errors):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    open_components(page, live_server, 1280, "light")
    assert button_state_failures(page) == []


def test_keyboard_focus_is_visible_on_every_button_type(
    page, live_server, ui_world, browser_errors
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    open_components(page, live_server, 1280, "light")
    ring = page.evaluate(
        """() => { const p = document.createElement('i');
          p.style.boxShadow = '0 0 0 var(--ring-width) var(--ring)'; document.body.append(p);
          const s = getComputedStyle(p).boxShadow; p.remove(); return s; }"""
    )
    page.emulate_media(reduced_motion="reduce")  # settled values, not mid-transition ones
    seen: dict[str, str] = {}
    for _ in range(120):
        page.keyboard.press("Tab")
        page.wait_for_timeout(60)
        state = page.evaluate(
            """() => { const e = document.activeElement;
              return e && e.closest('[data-column=default]')
                ? [e.dataset.kind, e.matches(':focus-visible'),
                  getComputedStyle(e).boxShadow] : null }"""
        )
        if state:
            kind, visible, shadow = state
            assert visible, kind
            seen[kind] = shadow
        if len(seen) == len(TYPES):
            break
    assert sorted(seen) == sorted(TYPES)
    assert {kind: shadow for kind, shadow in seen.items() if shadow != ring} == {}


def test_reduced_motion_makes_every_transition_and_animation_instant(
    page, live_server, ui_world, browser_errors
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.emulate_media(reduced_motion="reduce")
    open_components(page, live_server, 1280, "light")
    slow = page.evaluate(
        """() => [...document.querySelectorAll('main *, header *')].filter(e => {
          const s = getComputedStyle(e);
          return [...s.transitionDuration.split(','), ...s.animationDuration.split(',')]
            .some(d => parseFloat(d) > 0.001 * (d.includes('ms') ? 1000 : 1));
        }).map(e => e.tagName + '.' + String(e.className).slice(0, 30))"""
    )
    assert slow == []
    page.emulate_media(reduced_motion="no-preference")
    page.reload()
    settled(page)
    moving = page.evaluate(
        "() => getComputedStyle(document.querySelector('[data-column=default] button'))"
        ".transitionDuration"
    )
    assert float(moving.split(",")[0].rstrip("s")) > 0


def test_safe_areas_pad_the_top_bar_and_the_toasts(page, live_server, ui_world, browser_errors):
    """Feature 14: viewport-fit=cover, and every fixed edge keeps clear of the notch and bar."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 375, "height": 800})
    page.goto(live_server.url + "/preferences")
    settled(page)
    assert "viewport-fit=cover" in page.locator("meta[name=viewport]").get_attribute("content")
    cdp = page.context.new_cdp_session(page)
    cdp.send(
        "Emulation.setSafeAreaInsetsOverride",
        {"insets": {"top": 47, "bottom": 34, "left": 10, "right": 12}},
    )
    choose(page, "Appearance", "Dark")
    expect(toast(page)).to_be_visible()
    top = page.evaluate(
        "() => parseFloat(getComputedStyle(document.querySelector('header')).paddingTop)"
    )
    assert top >= 47, top
    bottom = page.evaluate(
        "() => parseFloat(getComputedStyle(document.querySelector('[class*=_stack_]'))"
        ".insetBlockEnd)"
    )
    assert bottom >= 34, bottom


# --- fonts, icons, theme -------------------------------------------------------------------------


def test_fonts_are_ibm_plex_from_the_bundle_and_icons_are_lucide(
    page, live_server, ui_world, browser_errors
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    fonts: list[str] = []
    page.on("response", lambda r: fonts.append(r.url) if r.url.endswith(".woff2") else None)
    open_components(page, live_server, 1280, "light")
    page.wait_for_function("() => document.fonts.status === 'loaded'")
    families = page.evaluate("() => [...new Set([...document.fonts].map(f => f.family))].sort()")
    assert families == ["IBM Plex Mono", "IBM Plex Sans"]
    assert page.evaluate("document.fonts.check('500 13.5px \"IBM Plex Sans\"')")
    assert fonts and all("ibm-plex" in url and "/static/web/" in url for url in fonts)
    body = page.evaluate("getComputedStyle(document.body).fontFamily")
    assert body.startswith('"IBM Plex Sans"')
    # every icon on the page is a Lucide svg
    icons = page.evaluate(
        "() => [...document.querySelectorAll('main svg')].map(s => s.getAttribute('class'))"
    )
    assert icons and all(c.startswith("lucide") for c in icons)


def test_the_theme_preference_applies_before_first_paint_and_follows_the_device(
    page, live_server, ui_world, browser_errors
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    seen: list[str] = []
    page.expose_function("seen", lambda theme: seen.append(theme))
    page.add_init_script(
        "document.addEventListener('DOMContentLoaded', () => window.seen("
        "document.documentElement.dataset.theme))"
    )
    # System follows the device, with no light flash for a dark device
    page.emulate_media(color_scheme="dark")
    page.goto(live_server.url + "/preferences")
    settled(page)
    assert seen[-1] == "dark"
    expect(page.locator("header img[src='/shiso-wordmark-white.svg']")).to_be_visible()
    expect(page.locator("header img[src='/shiso-wordmark.svg']")).to_be_hidden()
    # and keeps following it
    page.emulate_media(color_scheme="light")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    expect(page.locator("header img[src='/shiso-wordmark.svg']")).to_be_visible()
    # an explicit choice is saved and wins over the device, on the next load too
    choose(page, "Appearance", "Dark")
    expect(toast(page)).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    page.reload()
    settled(page)
    assert seen[-1] == "dark"
    assert 'data-theme="dark"' in page.request.get(live_server.url + "/preferences").text()
    expect(select_button(page, "Appearance")).to_contain_text("Dark")
    choose(page, "Appearance", "System")
    expect(page.locator("html")).to_have_attribute("data-theme", "light")


# --- how the tokens land on the real pages, in both themes ---------------------------------------


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", [1280])
def test_app_pages_in_the_new_tokens(
    page, live_server, found, ui_world, browser_errors, width, scheme
):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    project = ui_world["prod"].project

    def capture(name: str, route: str) -> None:
        settled(page)
        viewport_bounds(page, width)
        axe(page)
        gates(page, f"{name} [{scheme}]", route, width)
        page.screenshot(path=str(ARTIFACTS / f"{name}-{scheme}-{width}.png"), full_page=True)

    page.goto(live_server.url + "/projects")
    capture("projects", "/projects")
    page.goto(f"{live_server.url}/projects/{project.pk}?view=workspace")
    capture("project-workspace", f"/projects/{project.pk}")
    open_discovery(page, live_server)
    tick(page, "odoo-gamma")
    page.get_by_role("button", name="Adopt…", exact=True).click()
    expect(dialog(page)).to_be_visible()
    capture("discovery-adopt", "/discovery")
    page.keyboard.press("Escape")
    page.goto(f"{live_server.url}/hosts/{found.host.pk}?view=workspace")
    capture("server-workspace", f"/hosts/{found.host.pk}")


# --- the shared Select, bounded field groups and help tooltips ----------------------------------


def inside_viewport(page: Page, locator: Locator) -> None:
    box = locator.bounding_box()
    size = page.viewport_size
    assert box and size
    assert box["x"] >= 0 and box["y"] >= 0, box
    assert box["x"] + box["width"] <= size["width"] and box["y"] + box["height"] <= size["height"]


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", [1280])
def test_preferences_and_security_with_the_select_open(
    page, live_server, ui_world, browser_errors, width, scheme
):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    for route, name in (("/preferences", "preferences"), ("/security", "security")):
        page.goto(live_server.url + route)
        settled(page)
        gates(page, f"{name} [{scheme}]", route, width)
        if name == "preferences":
            trigger = select_button(page, "Appearance")
            trigger.click()
            popup = page.get_by_role("listbox", name="Appearance choices")
            expect(popup).to_be_visible()
            inside_viewport(page, popup)
            # the chosen item is a tint with a tick, never the browser's own highlight
            chosen = page.get_by_role("option", name="System", exact=True)
            expect(chosen).to_have_attribute("data-selected", "true")
            assert chosen.locator("svg.lucide-check").count() == 1
            gates(page, f"{name} open [{scheme}]", route, width)
            axe(page)
            page.screenshot(
                path=str(ARTIFACTS / f"{name}-select-{scheme}-{width}.png"), full_page=True
            )
            page.keyboard.press("Escape")
        else:
            axe(page)
            page.screenshot(path=str(ARTIFACTS / f"{name}-{scheme}-{width}.png"), full_page=True)


def test_settings_pages_pass_the_gates_and_keep_their_tab_bar(
    page, live_server, ui_world, browser_errors
):
    """Preferences and Security pass the gates on a wide screen; the tab bar never scrolls up and
    down; number fields have no browser spin arrows."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 1920, "height": 900})
    for route in ("/preferences", "/security"):
        page.goto(live_server.url + route)
        settled(page)
        gates(page, f"{route} on a wide screen", route, 1920)
    tabs = page.get_by_role("tablist", name="Settings")
    assert tabs.evaluate("e => e.scrollHeight <= e.clientHeight"), "the tab bar scrolls vertically"
    minutes = page.get_by_label("Sign out after inactivity (minutes)", exact=True)
    # appearance: textfield is what drops the arrows (Chromium cannot read the spin button's style)
    assert minutes.evaluate("e => getComputedStyle(e).appearance") == "textfield"


def test_the_select_works_by_keyboard_and_saves(page, live_server, ui_world, browser_errors):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/preferences")
    settled(page)
    trigger = select_button(page, "Appearance")
    trigger.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("listbox", name="Appearance choices")).to_be_visible()
    page.keyboard.type("Da")  # typeahead
    page.keyboard.press("Enter")
    expect(toast(page)).to_be_visible()
    expect(trigger).to_contain_text("Dark")
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")


def test_a_label_with_help_shows_its_icon_and_a_tooltip(
    page, live_server, ui_world, browser_errors
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(live_server.url + "/hosts")
    settled(page)
    page.get_by_role("button", name="New", exact=True).click()
    box = page.get_by_role("dialog", name="Add server")
    box.wait_for()
    # the mandatory dot, then the help icon, after the label
    location = box.get_by_role("button", name="Help: Location")
    expect(location).to_be_visible()
    assert box.locator("label[data-required]").count() == 1
    # hover opens it after a short delay, and it is linked by aria-describedby
    location.hover()
    tip = page.get_by_role("tooltip")
    expect(tip).to_contain_text("Where the server is")
    assert tip.get_attribute("id") in (location.get_attribute("aria-describedby") or "")
    axe(page)  # with the tooltip open
    gates(page, "add server help", "/hosts", 1280)
    page.screenshot(path=str(ARTIFACTS / "add-server-help-1280.png"))
    # Escape closes the tooltip; the Tab key goes from field to field, and the field itself is
    # described by its help
    page.keyboard.press("Escape")
    expect(page.get_by_role("tooltip")).to_have_count(0)
    page.mouse.move(5, 5)
    box.get_by_role("textbox", name="Location").focus()
    page.keyboard.press("Tab")
    provider = box.get_by_role("textbox", name="Provider")
    expect(provider).to_be_focused()
    expect(provider).to_have_accessible_description(re.compile("Who hosts it"))


# --- one connection banner, blocks that keep their data, and recovery ---------------------------


def go_offline(page: Page) -> None:
    page.route("**/api/v1/**", lambda route: route.abort("connectionfailed"))
    page.route("**/healthz", lambda route: route.abort("connectionfailed"))


def come_back(page: Page) -> None:
    page.unroute("**/api/v1/**")
    page.unroute("**/healthz")


def no_raw_errors(page: Page) -> None:
    text = page.locator("body").inner_text()
    for raw in ("Failed to fetch", "NetworkError when", "Load failed", "Review these messages"):
        assert raw not in text, raw


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", [1280])
def test_one_banner_when_the_server_is_unreachable_and_recovery(
    page, live_server, ui_world, browser_errors, width, scheme
):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    env = ui_world["prod"]
    page.goto(f"{live_server.url}/environments/{env.pk}")
    settled(page)
    page.get_by_role("button", name="Edit", exact=True).click()
    name = page.get_by_role("textbox", name="Name", exact=True)
    before = name.input_value()
    name.fill("Kept while offline")
    go_offline(page)
    page.get_by_role("button", name="Save changes", exact=True).click()
    banner = page.get_by_role("alert").filter(has_text="Can't reach SHISO right now.")
    expect(banner).to_have_count(1)
    expect(banner).to_contain_text("It last answered at")
    # one cause, one banner: nothing else raises an alert, and no raw text shows
    expect(page.get_by_role("alert")).to_have_count(1)
    no_raw_errors(page)
    expect(name).to_have_value("Kept while offline")  # the edit is kept
    retry = banner.get_by_role("button", name="Retry now")
    assert re.search(r"button|iconButton", retry.get_attribute("class") or "")
    assert retry.locator("svg.lucide-refresh-cw").count() == 1
    gates(page, f"offline [{scheme}]", f"/environments/{env.pk}", width)
    page.screenshot(path=str(ARTIFACTS / f"offline-{scheme}-{width}.png"), full_page=True)
    # the server comes back: the app notices by itself and saves what was kept
    come_back(page)
    expect(banner).to_have_count(0, timeout=15000)
    page.wait_for_function("() => !document.querySelector('[class*=_connection_]')")
    for _ in range(
        50
    ):  # the kept change is saved by the app itself, a moment after the banner goes
        env.refresh_from_db()
        if env.name == "Kept while offline":
            break
        time.sleep(0.2)
    assert env.name == "Kept while offline", (before, env.name)
    expect(page.get_by_role("alert")).to_have_count(0)
    page.screenshot(path=str(ARTIFACTS / f"recovered-{scheme}-{width}.png"), full_page=True)


def test_the_new_gates_can_each_fail(page, live_server, ui_world, browser_errors):
    """A native select and a browser-default button are each seen by the gate that exists for
    them (decision 0130)."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(live_server.url + "/preferences")
    settled(page)
    gates(page, "preferences clean", "/preferences", 1280)
    page.evaluate(
        """() => {
          const main = document.querySelector('main');
          main.append(document.createElement('select'));
          main.querySelector('select').append(new Option('Native', 'n'));
          const plain = document.createElement('button');
          plain.textContent = 'Plain';
          main.append(plain);
        }"""
    )
    failures: list[str] = []
    ui_gates(page, "mutated", "/preferences", 1280, failures)
    text = "\n".join(failures)
    for family in ("native select:", "default button:"):
        assert family in text, (family, text)


def test_the_state_and_text_gates_can_each_fail(page, live_server, ui_world, browser_errors):
    """Mutation proof: one broken button variant (focus), text under 11px and a text character as
    an icon are each named by their gate."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    open_components(page, live_server, 1280, "light")
    assert button_state_failures(page) == []
    # inline declarations (the CSP forbids a style tag): each wins over the shared rule
    page.evaluate(
        """() => {
          const one = (sel, css) => document.querySelectorAll(sel).forEach(e => {
            for (const [k, v] of Object.entries(css)) e.style.setProperty(k, v, 'important');
          });
          one('[data-column="focus"] button[data-kind="ghost"]', { 'box-shadow': 'none' });
        }"""
    )
