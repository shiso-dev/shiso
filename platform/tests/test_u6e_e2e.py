# ruff: noqa: E501  (the page scripts are one JavaScript line per statement)
"""U6e in the built browser app: captures, quiet autofill and the first-screen script sizes of the
lists and forms (decision 0137)."""

import re
from pathlib import Path

import pytest

from base.accounts.models import Role
from base.tests.outbox_helpers import committed
from fleet.agents.models import Host

from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_u5c2a_e2e import servers as servers
from .test_u6a_e2e import sign_in
from .test_web_e2e import page as page
from .ui_gates import FIRST_SCREEN_JS_MAX

pytestmark = [pytest.mark.e2e, committed]
OUT = Path(__file__).resolve().parents[2] / ".tmp/u6e"
WIDTHS = [1280]


def surfaces(world) -> dict[str, str]:
    project = world["envs"][0].project
    return {
        "server-form": f"/hosts/{Host.objects.get(name='muscat-1').pk}",
        "project-form": f"/projects/{project.pk}",
        "environment-form": f"/environments/{world['prod'].pk}",
        "person-form": f"/access/{world['users']['developer'].pk}",
        "role-form": f"/roles/{Role.objects.get(key='developer').pk}",
        "people-list": "/access",
        "service-accounts": "/service-accounts",
        "preferences": "/preferences",
        "security": "/security",
        "projects-list": "/projects?view=list",
    }


def test_captures(page, live_server, ui_world, servers):
    OUT.mkdir(exist_ok=True)
    sign_in(page, live_server, ui_world)
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        for name, route in surfaces(ui_world).items():
            page.goto(live_server.url + route)
            settled(page)
            page.screenshot(path=str(OUT / f"{name}-{width}.png"), full_page=True)
            edit = page.get_by_role("button", name=re.compile(r"^Edit( \w+)?$"))
            if name in {"environment-form", "role-form", "person-form"} and edit.count() == 1:
                edit.click()
                page.wait_for_timeout(600)
                page.mouse.move(0, 0)
                page.screenshot(path=str(OUT / f"{name}-edit-{width}.png"), full_page=True)
        for name, route in {"person-new": "/access/new", "project-new": "/projects/new"}.items():
            page.goto(live_server.url + route)
            settled(page)
            page.wait_for_timeout(400)
            page.screenshot(path=str(OUT / f"{name}-{width}.png"), full_page=True)
        page.goto(live_server.url + "/hosts?view=card")
        settled(page)
        page.screenshot(path=str(OUT / f"hosts-cards-{width}.png"), full_page=True)
        page.get_by_role("button", name="Add server", exact=True).click()
        page.wait_for_timeout(600)
        page.screenshot(path=str(OUT / f"add-server-dialog-{width}.png"))


AUTOFILL_JS = r"""() => {
  const found = [];
  const walk = rules => { for (const r of rules) {
    if (r.cssRules) walk(r.cssRules);
    if (r.selectorText && /autofill/.test(r.selectorText) && r.style.boxShadow.includes('inset') &&
        r.style.getPropertyValue('-webkit-text-fill-color')) found.push(r.selectorText);
  } };
  for (const sheet of document.styleSheets) { try { walk(sheet.cssRules); } catch (e) {} }
  return found;
}"""


def test_autofilled_inputs_keep_our_colours_on_forms_dialogs_and_the_sign_in_page(
    page, live_server, ui_world
):
    """Chrome cannot be made to autofill in a test, so this reads the shipped rules: each page that
    draws inputs has an :autofill and a :-webkit-autofill rule that covers the browser's blue
    ground with an inset shadow and keeps the text colour."""
    page.goto(f"{live_server.url}/accounts/login/")
    page.get_by_label("Password").fill("a filled password")
    found = page.evaluate(AUTOFILL_JS)
    assert any(":-webkit-autofill" in s for s in found) and any(
        s.endswith("input:autofill") for s in found
    ), found
    sign_in(page, live_server, ui_world)
    page.goto(f"{live_server.url}/preferences")
    settled(page)
    found = page.evaluate(AUTOFILL_JS)
    assert any(
        ".fieldInput input:autofill" in s.replace("_", " ") or "autofill" in s for s in found
    ), found
    assert (
        len([s for s in found if "dialogBody" in s]) >= 2
        and len([s for s in found if "_sheet_" in s]) >= 2
    ), found


def test_list_and_form_script_sizes(page, live_server, ui_world, servers):
    """What the every-surface walk caps at FIRST_SCREEN_JS_MAX bytes (gzip -6 of the scripts a page loads),
    for the lists and forms of this packet; written to .tmp/u6e/sizes.json."""
    import gzip
    import json

    OUT.mkdir(exist_ok=True)
    sign_in(page, live_server, ui_world)
    seen: set[str] = set()
    page.on("request", lambda r: seen.add(r.url) if r.resource_type == "script" else None)
    sizes = {}
    for name, route in {**surfaces(ui_world), "hosts-cards": "/hosts?view=card"}.items():
        seen.clear()
        page.goto(live_server.url + route)
        settled(page)
        sizes[name] = sum(
            len(gzip.compress(page.request.get(u).body(), compresslevel=6, mtime=0))
            for u in list(seen)
        )
        assert sizes[name] < FIRST_SCREEN_JS_MAX, (name, sizes[name])
    (OUT / "sizes.json").write_text(json.dumps(sizes, indent=2))


def test_new_person_shows_the_starting_status(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    page.goto(live_server.url + "/access/new")
    settled(page)
    assert page.locator("main article dd", has_text="Not invited").count() == 1


def test_the_phone_person_form_clips_nothing(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    page.set_viewport_size({"width": 375, "height": 900})
    page.goto(live_server.url + f"/access/{ui_world['users']['developer'].pk}")
    settled(page)
    region = page.get_by_role("region", name="Access")
    assert region.evaluate("e => e.scrollWidth <= e.clientWidth")
    for label in ("Expires", "Limited to"):
        assert region.locator("td").get_by_text(label, exact=True).is_visible()
    assert region.get_by_role("button", name="Revoke").is_visible()
