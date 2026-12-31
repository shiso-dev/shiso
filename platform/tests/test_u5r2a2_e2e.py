# ruff: noqa: E501  (the page scripts are one JavaScript line per statement)
"""U5r2a part 2 in the built browser app: the form fixes the review walk found, the gates that
were missing mutation proofs, and the dialogs, card view and states that part 1 left open."""

import re

import pytest
from playwright.sync_api import Page, expect

from base.tenancy.models import Environment
from base.tests.model_urls import model_url
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, ui_gates
from .test_u5c3a_e2e import dialog, tick
from .test_u5c3a_e2e import found as found
from .test_u5r2a_e2e import BOTH, failures_of, inject, look
from .test_web_e2e import ROOT
from .test_web_e2e import page as page
from .ui_gates_r2a import HINT_JS, r2a_failures

pytestmark = [pytest.mark.e2e, committed]


def test_editing_an_environment_shows_its_short_name_and_saving_unchanged_keeps_the_name(
    page, live_server, ui_world
):
    """A2: the title input is bound to `name` (stored as "Acme ERP / Production") and shows the
    short name view mode shows; saving with no change must not rename the record."""
    prod = ui_world["prod"]
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + f"/environments/{prod.pk}")
    settled(page)
    page.get_by_role("button", name=re.compile(r"^Edit")).click()
    title = page.locator("main [data-title] textarea")
    assert title.input_value() == "Production"
    title.press("Enter")  # submits the form with nothing changed
    page.wait_for_timeout(1500)
    assert Environment.objects.get(pk=prod.pk).name == "Acme ERP / Production"
    if not title.count():
        page.get_by_role("button", name=re.compile(r"^Edit")).click()
    title.fill("Production live")
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.wait_for_function("() => !document.querySelector('main [data-title] textarea')")
    assert Environment.objects.get(pk=prod.pk).name == "Production live"


# --- captures beside the mock, and the dialogs ----------------------------------------------------

PART2 = ROOT / ".tmp/u5r2a/part2"


def snap(page: Page, name: str, scheme: str, width: int) -> None:
    PART2.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(PART2 / f"{name}-{scheme}-{width}.png"), full_page=True)


@pytest.mark.parametrize("scheme,width", BOTH)
def test_captures_beside_the_mock(page, live_server, ui_world, found, scheme, width):
    """form.html: an environment form in its project workspace. discovery.html: /discovery with
    the adopt dialog open. Both gates-checked, then captured."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, scheme, width)
    project = ui_world["prod"].project
    page.goto(f"{live_server.url}/projects/{project.pk}?view=workspace")
    settled(page)
    page.locator("aside[aria-label='Workspace items'] li a").first.click()
    settled(page)
    failures: list[str] = []
    ui_gates(page, "mock-form", "/projects", width, failures)
    failures += r2a_failures(page)
    snap(page, "mock-form", scheme, width)
    page.goto(f"{live_server.url}/discovery")
    settled(page)
    tick(page, "beta_cand")
    page.get_by_role("button", name="Adopt…", exact=True).click()
    dialog(page).wait_for()
    ui_gates(page, "mock-discovery", "/discovery", width, failures)
    failures += r2a_failures(page)
    snap(page, "mock-discovery", scheme, width)
    assert failures == [], "\n".join(dict.fromkeys(failures))


def test_a_short_value_is_not_cut_off_and_the_gate_sees_a_cut_one(
    page, live_server, ui_world, found
):
    """B9: the Discovery Kind column fits "PostgreSQL server". Mutation proof: squeezing the
    column makes the truncation gate name it."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/discovery")
    settled(page)
    assert [x for x in r2a_failures(page) if x.startswith("truncated")] == []
    inject(page, "main td { max-inline-size: 60px !important; overflow: hidden; }")
    inject(page, "main td * { max-inline-size: 60px; overflow: hidden; text-overflow: ellipsis; }")
    assert any(x.startswith("truncated") for x in r2a_failures(page))


STATE_JS = r"""() => {
  const out = [];
  for (const e of document.querySelectorAll('main [role=alert]')) {
    if (/Error|undefined|\[object|{|\b5\d\d\b/.test(e.textContent)) out.push(`raw text in an alert: "${e.textContent.trim().slice(0, 60)}"`);
    const retry = e.querySelector('button, a[role=button]');
    if (retry && !/button/i.test(retry.className)) out.push('the retry control is not the shared Button');
  }
  for (const e of document.querySelectorAll('main p[class*=emptyState]'))
    if (!e.querySelector('svg')) out.push('an empty state without the shared icon');
  return out;
}"""


@pytest.mark.parametrize(
    "route", ["/projects?view=list", "/hosts?view=card", "/projects?view=list&group_by=client"]
)
def test_a_failed_load_shows_the_shared_notice_and_a_filter_with_no_match_the_shared_empty_state(
    page, live_server, ui_world, route
):
    """B5: load error, nothing matches and not found use ErrorNotice or EmptyState, the shared
    Button and plain words."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    handler = lambda r: r.fulfill(  # noqa: E731
        status=500, content_type="application/json", body='{"detail": "boom"}'
    )
    api = "**" + model_url(route.split("?")[0].strip("/")) + "?*"
    page.route(api, handler)
    page.goto(live_server.url + route)
    page.wait_for_selector("main [role=alert]", timeout=20000)
    assert failures_of(page, STATE_JS) == []
    assert page.get_by_role("button", name="Try again").first.is_visible()
    page.unroute(api, handler)
    page.goto(live_server.url + route + ("&" if "?" in route else "?") + "search=zzzzqqq")
    settled(page)
    assert page.locator("main p[class*=emptyState][data-match]").count() == 1
    assert failures_of(page, STATE_JS) == []


def test_a_missing_record_says_page_not_found_with_no_try_again(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/environments/99999999")
    expect(page.locator("main h1")).to_have_text("Page not found", timeout=15000)
    assert page.get_by_role("button", name="Try again").count() == 0


@pytest.mark.parametrize("scheme,width", BOTH)
def test_the_auto_sign_out_dialog_is_design_b(page, live_server, ui_world, settings, scheme, width):
    """B4: the dialog that opens before the session times out (the clock is shortened as in
    test_u5c2d_e2e), gates-checked and captured."""
    settings.SHISO_SESSION_LIMITS_SECONDS = (12, 3600)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, scheme, width)
    page.goto(f"{live_server.url}/clients?view=list")
    warning = page.get_by_role("dialog", name="Signing out soon", exact=True)
    expect(warning).to_be_visible(timeout=20_000)
    failures: list[str] = []
    ui_gates(page, "auto sign-out", "/clients", width, failures)
    failures += r2a_failures(page)
    footer = page.evaluate(
        "() => { const f = document.querySelector('[role=dialog] [class*=dialogFooter]');"
        " return f && getComputedStyle(f).backgroundColor; }"
    )
    assert footer and footer != "rgba(0, 0, 0, 0)", "the dialog footer has the sunken ground"
    snap(page, "dialog-auto-sign-out", scheme, width)
    assert failures == [], "\n".join(dict.fromkeys(failures))


@pytest.mark.parametrize("scheme,width", BOTH)
def test_card_views_sit_on_the_card_shadow_in_both_themes(
    page, live_server, ui_world, found, scheme, width
):
    """B3: the card view's cards use the card shadow on the page ground, with contrast and the
    walk's gates; captured for the review."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, scheme, width)
    failures: list[str] = []
    for route in ("/hosts?view=card", "/clients?view=card", "/projects?view=card"):
        page.goto(live_server.url + route)
        settled(page)
        if not page.locator("main ul[class*=cards] a").count():
            continue
        cards = page.locator("main ul[class*=cards] li").count()
        assert page.locator("main ul[class*=cards] [class*=cardIcon] svg").count() == cards, route
        ui_gates(page, route, route.split("?")[0], width, failures)
        failures += r2a_failures(page)
        snap(page, "card-" + route.split("?")[0].strip("/"), scheme, width)
    assert failures == [], "\n".join(dict.fromkeys(failures))


def test_the_permanent_hint_gate_fails_when_broken(page, live_server, ui_world):
    """B12 mutation proof. A clean page passes; a hint line under an unfocused field makes the gate fail."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/environments/new")
    settled(page)
    assert [x for x in failures_of(page, HINT_JS)] == []
    page.evaluate(
        "() => { const p = document.createElement('p'); p.textContent = 'Pick one of the stages';"
        " document.querySelector('main dl dd').append(p); }"
    )
    assert any(x.startswith("hint:") for x in failures_of(page, HINT_JS))


def test_an_icon_only_button_shows_no_text_and_the_gate_sees_one_that_does(
    page, live_server, ui_world, found
):
    """The dialog close button is the shared icon-only Button. Mutation proof: un-hide its name."""
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(live_server.url + "/discovery")
    settled(page)
    tick(page, "beta_cand")
    page.get_by_role("button", name="Adopt…", exact=True).click()
    dialog(page).wait_for()
    assert [x for x in r2a_failures(page) if x.startswith("icon button")] == []
    inject(page, "[role=dialog] [class*=iconButton] [class*=_sr_] { all: unset; }")
    assert any(x.startswith("icon button") for x in r2a_failures(page))
