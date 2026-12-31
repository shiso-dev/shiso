"""U6c2 in the built browser app: a person's permissions on /access/<id> and all 19 on the role
form. The API is checked after every step; the page gates run on each new page."""

from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import expect

from base.accounts.level_sets import SHOWN_GROUPS
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, ui_gates
from .test_u6a_e2e import api, open_person, person, sign_in
from .test_web_e2e import axe as axe
from .test_web_e2e import page as page
from .ui_select import choose, select_button

pytestmark = [pytest.mark.e2e, committed]

OUT = Path(__file__).resolve().parents[2] / ".tmp/u6c"


def level(page, live_server, pk: int, capability: str) -> dict[str, Any]:
    return next(
        p for p in person(page, live_server, pk)["permissions"] if p["capability"] == capability
    )


def test_raise_clear_and_lower_one_permission_for_a_person(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    pk = ui_world["users"]["developer"].pk
    open_person(page, live_server, pk)
    section = page.get_by_role("region", name="Projects and deployments")
    expect(section.get_by_text("Approve production").first).to_be_visible()
    assert level(page, live_server, pk, "approve_prod_change")["override"] is None

    choose(page, "Approve production", "All")
    expect(select_button(page, "Approve production")).to_contain_text("All")
    row = level(page, live_server, pk, "approve_prod_change")
    assert (row["override"], row["differs"]) == ("all", True)

    choose(page, "Approve production", "Same as role")
    expect(select_button(page, "Approve production")).to_contain_text("Same as role")
    assert level(page, live_server, pk, "approve_prod_change")["override"] is None

    choose(page, "View logs", "None")  # a shown permission (decision 0148 hides unread ones)
    expect(select_button(page, "View logs")).to_contain_text("None")
    row = level(page, live_server, pk, "view_logs")
    assert (row["override"], row["lines"][0]["effective_level"]) == ("none", "none")
    expect(page.get_by_text("Download backups")).to_have_count(0)  # nothing reads it yet


def test_a_role_level_is_edited_on_the_role_form(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    roles = api(page, live_server, "role-settings")["results"]
    developer = next(r for r in roles if r["key"] == "developer")
    page.goto(f"{live_server.url}/roles/{developer['id']}")
    settled(page)
    for group in SHOWN_GROUPS:  # only groups holding a permission a feature reads (0148)
        expect(page.get_by_role("heading", name=group)).to_be_visible()
    page.get_by_role("button", name="Edit", exact=True).click()
    assert developer["view_logs"] == "assigned"
    choose(page, "View logs", "All")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    assert api(page, live_server, f"role-settings/{developer['id']}")["view_logs"] == "all"


def test_the_administrator_role_form_offers_no_edit(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    roles = api(page, live_server, "role-settings")["results"]
    admin = next(r for r in roles if r["key"] == "administrator")
    page.goto(f"{live_server.url}/roles/{admin['id']}")
    settled(page)
    edit = page.get_by_role("button", name="Edit", exact=True)
    assert edit.get_attribute("aria-disabled") == "true"
    edit.hover()  # the engine shows a refused action's reason on hover and focus
    expect(page.get_by_text(admin["actions"]["edit"]["reason"])).to_be_visible()


def test_a_refused_person_shows_the_reason_once(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    pk = ui_world["users"]["administrator"].pk
    open_person(page, live_server, pk)
    reason = person(page, live_server, pk)["actions"]["set_permission"]["reason"]
    expect(page.get_by_text(reason)).to_have_count(1)
    expect(select_button(page, "View logs")).to_be_disabled()


def test_the_new_pages_pass_the_gates_and_do_not_scroll_sideways(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    pk = ui_world["users"]["developer"].pk
    roles = api(page, live_server, "role-settings")["results"]
    routes = ["/roles", f"/access/{pk}"] + [f"/roles/{r['id']}" for r in roles[:2]]
    failures: list[str] = []
    for width in (1280,):
        page.set_viewport_size({"width": width, "height": 900})
        for route in routes:
            page.goto(f"{live_server.url}{route}")
            settled(page)
            ui_gates(page, route, route, width, failures)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                route,
                width,
            )
        axe(page)
    assert failures == []


def test_captures(page, live_server, ui_world):
    sign_in(page, live_server, ui_world)
    pk = ui_world["users"]["developer"].pk
    roles = api(page, live_server, "role-settings")["results"]
    dev = next(r for r in roles if r["key"] == "developer")
    adm = next(r for r in roles if r["key"] == "administrator")
    open_person(page, live_server, pk)
    choose(page, "Approve production", "All")
    expect(select_button(page, "Approve production")).to_contain_text("All")
    OUT.mkdir(exist_ok=True)
    for width in (1280,):
        page.set_viewport_size({"width": width, "height": 900})

        def shot(name: str, width: int = width) -> None:
            page.wait_for_timeout(400)
            page.screenshot(path=str(OUT / f"u6c2-{name}-{width}.png"), full_page=True)

        page.goto(f"{live_server.url}/roles/{dev['id']}")
        settled(page)
        shot("role-read")
        page.get_by_role("button", name="Edit", exact=True).click()
        choose(page, "View logs", "All")  # a change shows Save and Discard
        expect(page.get_by_role("button", name="Save changes", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Discard changes", exact=True)).to_be_visible()
        shot("role-edit")
        page.goto(f"{live_server.url}/roles/{adm['id']}")
        settled(page)
        shot("role-administrator")
        open_person(page, live_server, pk)
        shot("person-permissions")
        open_person(page, live_server, ui_world["users"]["administrator"].pk)
        shot("person-refused")
