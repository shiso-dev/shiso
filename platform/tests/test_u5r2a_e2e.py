# ruff: noqa: E501  (ACCOUNT_GATES_JS is page script)
"""U5r2a in the built browser app: part 0 of the U5r1 review, the pane icons, the Attention text
gate, the account pages in design B with the remembered theme, and the
full walk (decision 0130)."""

import itertools
import json
import os
import re
from typing import Any, cast

import pytest
from playwright.sync_api import Page, expect

from base.accounts.models import Grant, Role, User
from base.tenancy.models import Environment
from base.tests.mfa_helpers import add_totp
from base.tests.outbox_helpers import committed
from base.view_engine.menu import declared_groups
from base.view_engine.registry import declarations

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, ui_gates, viewport_bounds
from .test_u5c3a_e2e import dialog, tick
from .test_u5c3a_e2e import found as found
from .test_web_e2e import ROOT, sign_out
from .test_web_e2e import axe as axe
from .test_web_e2e import page as page
from .ui_gates import button_state_failures
from .ui_gates_r2a import r2a_failures
from .ui_select import choose
from .walk_inventory import NOT_WALKED, Surface, inventory

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = ROOT / ".tmp/u5r2a"
WALK = ARTIFACTS / "part2" / "walk"
COMPONENTS = "/design/components"
BOTH = list(
    itertools.product(("light", "dark"), (1280,))
)  # theme x width; a phone test sets its own


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def shot(page: Page, name: str) -> None:
    WALK.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(WALK / f"{slug(name)}.png"), full_page=True)


def look(page: Page, scheme: str, width: int) -> None:
    page.emulate_media(color_scheme=cast(Any, scheme))
    page.set_viewport_size({"width": width, "height": 900})


def inject(page: Page, css: str) -> None:
    """Add a rule through the CSSOM (the page's CSP forbids an inline style tag)."""
    page.evaluate(
        "css => { const s = new CSSStyleSheet(); s.replaceSync(css);"
        " document.adoptedStyleSheets = [...document.adoptedStyleSheets, s]; }",
        css,
    )


def failures_of(page: Page, script: str) -> list[str]:
    return list(page.evaluate(script))


# --- part 0 --------------------------------------------------------------------------------------


def test_a_loading_button_keeps_its_fill_and_box(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + COMPONENTS)
    settled(page)
    page.emulate_media(reduced_motion="reduce")
    for kind in ("primary", "secondary", "ghost", "danger", "danger-soft", "link"):
        read = (
            "kind => { const s = getComputedStyle(document.querySelector("
            "`[data-column=%s] button[data-kind=${kind}]`));"
            " return [s.backgroundColor, s.boxShadow, s.opacity, s.borderTopWidth]; }"
        )
        loading = page.evaluate(read % "loading", kind)
        default = page.evaluate(read % "default", kind)
        assert loading == default, (kind, loading, default)
    assert button_state_failures(page) == []


def test_the_select_shows_the_error_tint_and_labels_use_one_weight(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    for scheme, width in BOTH:
        look(page, scheme, width)
        page.goto(live_server.url + COMPONENTS)
        settled(page)
        tint = page.evaluate(
            """() => { const p = document.createElement('i');
              p.style.background = 'var(--status-danger-bg)'; document.body.append(p);
              const c = getComputedStyle(p).backgroundColor; p.remove(); return c; }"""
        )
        bad = page.locator('main [data-state="error"] [class*="selectButton"]')
        assert bad.count() >= 1
        for index in range(bad.count()):
            colour = bad.nth(index).evaluate("e => getComputedStyle(e).backgroundColor")
            assert colour == tint, (scheme, width, colour)
        weights = page.evaluate(
            "() => [...document.querySelectorAll('main dt label')].map("
            "e => getComputedStyle(e).fontWeight)"
        )
        assert weights and set(weights) == {"500"}
        # no "Attention" parent: a standalone administrator page
        assert "Attention" not in page.locator("[data-page-frame]").inner_text()
        assert page.locator('main a[href="/attention"]').count() == 0


# --- the pane, with its icons --------------------------------------------------------------------


@pytest.mark.parametrize("scheme,width", BOTH)
def test_pane_groups_and_items_show_the_icons_their_views_declare(
    page, live_server, ui_world, found, scheme, width
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, scheme, width)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    project = ui_world["prod"].project
    page.goto(f"{live_server.url}/projects/{project.pk}?view=workspace")
    settled(page)
    pane = page.locator("aside[aria-label='Workspace items']")
    groups = {"Production": "globe", "Staging": "flask-conical", "Development": "code-xml"}
    for label, icon in groups.items():
        summary = pane.locator("summary").filter(has_text=label)
        expect(summary.locator(f"svg.lucide-{icon}")).to_have_count(1)
    items = pane.locator("li a")
    assert items.count() > 20
    for index in range(items.count()):
        assert items.nth(index).locator("svg.lucide-database").count() == 1
    page.screenshot(path=str(ARTIFACTS / f"pane-project-{scheme}-{width}.png"), full_page=True)
    page.goto(f"{live_server.url}/hosts/{found.host.pk}?view=workspace")
    settled(page)
    kinds = {"Odoo services": "box", "PostgreSQL": "cylinder", "Web proxy": "network"}
    for label, icon in {**kinds, "Found but not adopted": "radar"}.items():
        summary = pane.locator("summary").filter(has_text=label)
        if summary.count():
            expect(summary.locator(f"svg.lucide-{icon}")).to_have_count(1)
    expect(pane.locator("summary").filter(has_text="Found but not adopted")).to_have_count(1)
    found_group = pane.locator("details").filter(has=page.locator("summary", has_text="Found but"))
    for row in found_group.locator("li a").all():
        assert row.locator("svg.lucide-radar").count() == 1
    page.screenshot(path=str(ARTIFACTS / f"pane-server-{scheme}-{width}.png"), full_page=True)


def test_the_selected_pane_item_is_tinted_with_no_bar(page, live_server, ui_world, found):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    project = ui_world["prod"].project
    page.goto(f"{live_server.url}/projects/{project.pk}?view=workspace&child={ui_world['prod'].pk}")
    settled(page)
    style = page.locator("aside li a[aria-current]").first.evaluate(
        """e => { const s = getComputedStyle(e);
          return [s.backgroundColor, s.color, s.borderLeftWidth, s.boxShadow]; }"""
    )
    assert style[0] != "rgba(0, 0, 0, 0)" and style[2] == "0px" and style[3] == "none"


# --- Attention and the repeat gate ---------------------------------------------------------------


def test_attention_rows_do_not_repeat_their_status_chip(page, live_server, ui_world, found):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/attention")
    settled(page)
    rows = page.locator("main tbody tr")
    assert rows.count() > 3
    for index in range(rows.count()):
        cells = rows.nth(index).locator("td").all_inner_texts()
        chip = next(c for c in cells if c.strip())
        assert not any(
            other.strip().lower().startswith(chip.strip().lower()) for other in cells[1:]
        ), cells
    assert [f for f in r2a_failures(page) if f.startswith("repeat")] == []
    # mutation proof: text that starts with the chip's words is caught
    page.evaluate(
        """() => { const r = document.querySelector('main tbody tr');
          const chip = r.querySelector('[class*="_status_"], [class*="_observed_"]');
          r.lastElementChild.textContent = chip.textContent.trim() + ': x'; }"""
    )
    assert any(line.startswith("repeat") for line in r2a_failures(page))


# --- the theme cookie and the account pages ------------------------------------------------------


def theme_of(page: Page) -> str:
    return str(page.evaluate("document.documentElement.dataset.theme"))


def test_the_app_sets_the_theme_cookie_without_personal_data(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    response = page.request.get(live_server.url + "/preferences")
    header = response.headers["set-cookie"].lower()
    assert "shiso_theme=system" in header and "samesite=lax" in header
    mine = next(p for p in header.splitlines() if p.startswith("shiso_theme="))
    assert "max-age=31536000" in mine and "httponly" not in mine


@pytest.mark.parametrize("device,chosen", [("dark", "Light"), ("light", "Dark")])
def test_the_theme_chosen_in_the_app_is_kept_on_the_sign_in_pages(
    page, live_server, ui_world, device, chosen
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.emulate_media(color_scheme=device)
    page.goto(live_server.url + "/preferences")
    settled(page)
    choose(page, "Appearance", chosen)
    saved = page.get_by_role("list", name="Notifications").get_by_text("Preferences saved.")
    expect(saved).to_be_visible()
    cookie = next(c for c in page.context.cookies() if c["name"] == "shiso_theme")
    assert cookie["value"] == chosen.lower()
    sign_out(page)
    assert any(c["name"] == "shiso_theme" for c in page.context.cookies())
    page.goto(live_server.url + "/accounts/login/")
    assert theme_of(page) == chosen.lower()
    # the HTML already says so, before any script runs
    assert (
        f'data-theme="{chosen.lower()}"'
        in page.request.get(live_server.url + "/accounts/login/").text()
    )


@pytest.mark.parametrize("device", ["dark", "light"])
def test_with_no_cookie_the_sign_in_page_follows_the_device(page, live_server, ui_world, device):
    page.emulate_media(color_scheme=device)
    page.goto(live_server.url + "/accounts/login/")
    assert theme_of(page) == device


ACCOUNT_GATES_JS = r"""() => {
  const out = [], shown = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const fields = 'main input:not([type=hidden]):not([type=checkbox]), main select, main textarea';
  for (const e of document.querySelectorAll(fields)) {
    if (!shown(e)) continue;
    const s = getComputedStyle(e);
    if (parseFloat(s.borderTopWidth) > 0 || parseFloat(s.borderLeftWidth) > 0) out.push('boxed input ' + e.name);
  }
  for (const e of document.querySelectorAll('main .btn, main button')) {
    if (!shown(e)) continue;
    const s = getComputedStyle(e);
    if (s.backgroundColor === 'rgb(239, 239, 239)') out.push('browser-default button ' + e.textContent.trim());
    if (s.boxShadow === 'none' && !e.disabled) out.push('button without its shadow ' + e.textContent.trim());
  }
  for (const e of document.querySelectorAll('main *')) {
    if (!e.children.length && e.textContent.trim() && shown(e) && parseFloat(getComputedStyle(e).fontSize) < 11)
      out.push('text under 11px: ' + e.textContent.trim().slice(0, 30));
  }
  return out;
}"""


@pytest.fixture
def mfa_user(db):
    user = User.objects.create(username="u5r2a-mfa")
    user.set_password("correct-horse-9-battery")
    user.save()
    add_totp(user)
    return user


@pytest.mark.parametrize("scheme,width", BOTH)
def test_the_account_pages_are_design_b(page, live_server, mfa_user, scheme, width):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    look(page, scheme, width)
    page.context.add_cookies([{"name": "shiso_theme", "value": scheme, "url": live_server.url}])
    page.goto(live_server.url + "/accounts/login/")
    assert theme_of(page) == scheme
    assert failures_of(page, ACCOUNT_GATES_JS) == []
    page.wait_for_timeout(500)
    page.screenshot(path=str(ARTIFACTS / f"signin-{scheme}-{width}.png"), full_page=True)
    page.get_by_label("Username").fill("u5r2a-mfa")
    page.get_by_label("Password").fill("correct-horse-9-battery")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url("**/accounts/2fa/authenticate/**")
    assert theme_of(page) == scheme
    assert failures_of(page, ACCOUNT_GATES_JS) == []
    assert page.locator("h1").inner_text() == "Enter your code"
    page.wait_for_timeout(500)  # the page change cross-fades
    page.screenshot(path=str(ARTIFACTS / f"mfa-code-{scheme}-{width}.png"), full_page=True)
    wordmark = page.locator(".wordmark img:visible").get_attribute("src")
    assert wordmark == ("/shiso-wordmark-white.svg" if scheme == "dark" else "/shiso-wordmark.svg")


# --- the full walk, from the generated inventory ---------------------------------------------------

OUTCOMES: dict[str, dict[str, str]] = {}  # role -> surface key -> walked / blocked / absent


def consultant(ui_world) -> User:
    user = User.objects.create(username="u5r2a-consultant")
    role = Role.objects.get(key="functional_consultant")
    Grant.objects.create(user=user, role=role, client=ui_world["prod"].client)
    return user


def blocked(page: Page) -> bool:
    text = " ".join(page.locator("main h1").all_text_contents()).strip()
    return text in {"Page not found", "Not found", "Not allowed"}


def open_surface(page: Page, live_server, surface: Surface, ui_world) -> str:
    """Put the page into the surface's mode. Returns "ok", or why there is nothing to walk."""
    # the delete dialog needs a record Delete is enabled for: one with nothing referring to it
    spare = ui_world.get("spare") or ui_world["envs"][0]
    route = surface.route.replace("{env}", str(spare.pk))
    page.goto(live_server.url + route)
    # a gate (set-up of two-step, sign-in) in the place of every page must not count as a walk
    assert "/accounts/" not in page.url, (surface.name, surface.mode, page.url)
    try:
        page.wait_for_selector("main h1", timeout=15000)
    except Exception:
        return "absent: no heading"
    if blocked(page):
        return "blocked: not allowed for this role or no such page"
    page.wait_for_function(
        "() => !document.querySelector('main [aria-busy=true]') && ![...document"
        ".querySelectorAll('main [role=status], main h1')].some(e => /Loading|Opening/"
        ".test(e.textContent))"
    )
    alert = page.locator("main [role=alert]")
    if alert.count() and surface.mode in ("create", "edit"):
        return "absent: " + alert.first.inner_text().strip()[:80]
    if surface.mode == "edit":
        edit = page.get_by_role("button", name=re.compile(r"^Edit"))
        if edit.count() != 1 or edit.get_attribute("aria-disabled") == "true":
            return "absent: no enabled Edit on this record for this role"
        edit.click()
        page.locator(
            "main article :is(input, textarea, [role=combobox], button[aria-haspopup])"
        ).first.wait_for()
    if surface.name == "dialog:add-server":
        add = page.get_by_role("button", name="New", exact=True)
        if add.count() != 1:
            return "blocked: no Add server for this role"
        add.click()
        page.get_by_role("dialog", name="Add server").wait_for()
    if surface.name == "dialog:adopt":
        if page.get_by_role("row").filter(has_text="beta_cand").count() != 1:
            return "blocked: no found items for this role"
        tick(page, "beta_cand")
        if page.get_by_role("button", name="Adopt…", exact=True).count() != 1:
            return "blocked: no Adopt for this role"
        page.get_by_role("button", name="Adopt…", exact=True).click()
        dialog(page).wait_for()
    if surface.name == "dialog:delete":
        gear = page.get_by_role("button", name=re.compile("Actions|More actions|Record actions"))
        if gear.count() == 0:
            return "blocked: no record menu for this role"
        gear.first.click()
        item = page.get_by_role("menuitem", name=re.compile("^Delete"))
        if item.count() == 0 or item.first.get_attribute("aria-disabled") == "true":
            return "blocked: no enabled Delete for this role"
        item.first.click()
        page.get_by_role("dialog").wait_for()
    return "ok"


def test_the_inventory_covers_every_declaration_menu_item_and_client_action(
    page, live_server, ui_world, found
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    surfaces = inventory(page, live_server)
    keys = {s.key for s in surfaces}
    for declaration in declarations().values():
        for mode in ("create", "edit"):
            assert f"{declaration.model}:{mode}|{mode}" in keys, declaration.model
        assert f"{declaration.model}:list|view" in keys
        if not declaration.list.route_field:  # else a row opens the record it is about
            assert f"{declaration.model}:form|view" in keys
        assert (f"{declaration.model}:card|view" in keys) == bool(declaration.card)
        assert (f"{declaration.model}:workspace|view" in keys) == bool(declaration.workspace)
    routes = {s.route.split("?")[0] for s in surfaces}
    for group in declared_groups():
        for item in group.items:
            assert item.route in routes, item.key
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    (ARTIFACTS / "inventory.json").write_text(
        json.dumps(
            {
                "surfaces": [f"{s.name} [{s.mode}] {s.route}" for s in surfaces],
                "not_walked": NOT_WALKED,
                "size": len(surfaces),
            },
            indent=2,
        )
    )


# The walk of one role. Each role's test lives in test_u5r2a_e2e_<role>.py (a file stays on one xdist
# worker, so three files run the three roles in parallel instead of 13 minutes on one worker).
def walk_the_inventory_by_role(page: Any, live_server: Any, ui_world: Any, role: str) -> None:
    authenticate(page, live_server, ui_world["users"]["administrator"])
    prod = ui_world["prod"]
    ui_world["spare"] = Environment.objects.create(
        project=prod.project, client=prod.client, name="Acme ERP / Spare", kind="development"
    )
    surfaces = [s for s in inventory(page, live_server) if s.mode != "account"]
    page.context.clear_cookies()
    user = consultant(ui_world) if role == "functional_consultant" else ui_world["users"][role]
    authenticate(page, live_server, user)
    failures: list[str] = []
    outcomes: dict[str, str] = {}
    for surface in surfaces:
        for scheme, width in BOTH:
            look(page, scheme, width)
            status = open_surface(page, live_server, surface, ui_world)
            outcomes[surface.key] = status
            if status != "ok":
                break
            if page.locator("main [role=alert]").count():
                outcomes[surface.key] = "ok, showing an alert"
            viewport_bounds(page, width)
            label = f"{surface.name} [{surface.mode} {role} {scheme}]"
            ui_gates(page, label, surface.route, width, failures)
            failures += [f"{label} at {width}: {line}" for line in r2a_failures(page)]
            if not os.environ.get("CI"):  # a person looks at these; CI does not upload them
                shot(page, f"{role}-{surface.name}-{surface.mode}-{scheme}-{width}")
    WALK.mkdir(parents=True, exist_ok=True)
    (WALK / f"outcomes-{role}.json").write_text(json.dumps(outcomes, indent=2))
    walked = [key for key, status in outcomes.items() if status.startswith("ok")]
    assert len(walked) > 8, outcomes
    assert failures == [], "\n".join(dict.fromkeys(failures))


@pytest.mark.parametrize("scheme,width", BOTH)
def test_walk_the_account_pages(page, live_server, ui_world, mfa_user, scheme, width):
    look(page, scheme, width)
    page.context.add_cookies([{"name": "shiso_theme", "value": scheme, "url": live_server.url}])
    failures: list[str] = []
    outcomes: dict[str, str] = {}

    def check(name: str) -> None:
        page.wait_for_timeout(450)  # the page change cross-fades
        assert theme_of(page) == scheme
        outcomes[name] = page.url
        found_ = failures_of(page, ACCOUNT_GATES_JS)
        failures.extend(f"{name} {scheme} {width}: {line}" for line in found_)
        shot(page, f"account-{name}-{scheme}-{width}")

    page.goto(live_server.url + "/accounts/login/")
    check("sign-in")
    page.goto(live_server.url + "/setup/not-a-real-token")
    check("link-expired")
    page.goto(live_server.url + "/accounts/login/")
    page.get_by_label("Username").fill("u5r2a-mfa")
    page.get_by_label("Password").fill("correct-horse-9-battery")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url("**/accounts/2fa/authenticate/**")
    check("mfa-code")
    page.goto(live_server.url + "/accounts/login/")
    page.context.clear_cookies()
    page.context.add_cookies([{"name": "shiso_theme", "value": scheme, "url": live_server.url}])
    authenticate(page, live_server, mfa_user)
    for name, route in (
        ("sign-out", "/accounts/logout/"),
        ("recovery-codes", "/accounts/2fa/recovery-codes/"),
        ("recovery-codes-new", "/accounts/2fa/recovery-codes/generate/"),
        ("totp-deactivate", "/accounts/2fa/totp/deactivate/"),
        ("reauthenticate", "/accounts/reauthenticate/"),
    ):
        response = page.goto(live_server.url + route)
        if not response or response.status >= 400 or "/accounts/" not in page.url:
            outcomes[name] = f"absent: {response and response.status} at {page.url}"
            continue
        check(name)
    WALK.mkdir(parents=True, exist_ok=True)
    (WALK / f"outcomes-account-{scheme}-{width}.json").write_text(json.dumps(outcomes, indent=2))
    assert failures == [], "\n".join(failures)


# --- contact sheets: every captured surface at a glance ------------------------------------------


@pytest.mark.parametrize("scheme,width", BOTH)
def test_contact_sheets(page, scheme, width):
    files = sorted(
        p for p in WALK.glob(f"*-{scheme}-{width}.png") if not p.name.startswith("sheet-")
    )
    assert files, "run the walks first"
    cells = "".join(
        f'<figure><img src="{p.name}" loading="eager"><figcaption>{p.stem.removesuffix(f"-{scheme}-{width}")}</figcaption></figure>'
        for p in files
    )
    html = WALK / f"sheet-{width}-{scheme}.html"
    html.write_text(
        "<!doctype html><meta charset=utf-8><style>body{margin:8px;background:#888;display:grid;"
        "grid-template-columns:repeat(8,1fr);gap:8px;font:10px sans-serif}figure{margin:0;"
        "background:#fff}img{display:block;width:100%;height:150px;object-fit:cover;"
        "object-position:top}figcaption{padding:2px 4px;height:26px;overflow:hidden;"
        f"word-break:break-all}}</style>{cells}"
    )
    page.set_viewport_size({"width": 1800, "height": 900})
    page.goto(html.as_uri())
    page.wait_for_load_state("load")
    page.screenshot(path=str(WALK / f"sheet-{width}-{scheme}.png"), full_page=True)
    html.unlink()
