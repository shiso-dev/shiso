"""The page stays where the person is, the incidents tab says what its time is, and cards stay on
one line."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.tenancy.models import Environment
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from monitoring.tests.alerts_helpers import make_incident

from .test_envlists_e2e import TOP, open_beside_the_side_list
from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
SLOW = 20_000  # a busy PC
EDIT = {"name": "Edit", "exact": True}


def lengthen(page: Any) -> None:
    """Room to scroll, inside the box the top line sticks in."""
    page.evaluate("""() => {
      const spacer = document.createElement('div');
      spacer.dataset.spacer = '';
      spacer.style.cssText = 'height:2000px;flex:none';
      document.querySelector('[data-page-frame]').parentElement.append(spacer);
    }""")


def sign_in(page: Any, live_server: Any, path: str, size: tuple[int, int]) -> None:
    ensure_roles()
    authenticate(page, live_server, make_admin("repair-admin"))
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.goto(live_server.url + path)


def scroll(page: Any, to: int) -> int:
    page.evaluate(f"window.scrollTo(0, {to})")
    return int(page.evaluate("window.scrollY"))


def stays(page: Any, at: int) -> None:
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)  # a scroll that comes late
    assert abs(page.evaluate("window.scrollY") - at) <= 2, (at, page.evaluate("window.scrollY"))


def press(page: Any, control: Any) -> None:
    """A person's mouse: `click()` would first scroll a sticky button "into view" itself."""
    expect(control).to_be_visible(timeout=SLOW)
    box = control.bounding_box()
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)


def rename(page: Any) -> None:
    press(page, page.get_by_role("button", **EDIT))
    page.get_by_role("textbox", name="Name", exact=True).fill("Renamed")
    at = scroll(page, 300)
    assert at == 300
    with page.expect_response(lambda r: r.request.method == "PATCH"):
        press(page, page.get_by_role("button", name="Save"))
    expect(page.get_by_role("heading", name="Renamed").first).to_be_visible(timeout=SLOW)
    stays(page, at)


@pytest.mark.parametrize("of", ["projects", "clients"])
def test_saving_a_new_name_leaves_the_page_where_it_is(page, live_server, world, of):  # noqa: F811
    record = world.a1 if of == "projects" else world.a
    sign_in(page, live_server, f"/{of}/{record.pk}", (1440, 600))
    expect(page.get_by_role("button", **EDIT)).to_be_visible(timeout=SLOW)
    lengthen(page)
    rename(page)


def test_saving_a_new_name_beside_the_side_list_stays(page, live_server, world):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, make_admin("repair-admin"))
    env = world.envs["A1-stg"]
    open_beside_the_side_list(page, live_server, env, (1440, 600))
    # the project's page, shown first, has tabs and Edit too
    expect(page.get_by_role("heading", name=env.name, level=1)).to_be_visible(timeout=SLOW)
    lengthen(page)
    rename(page)


def focused(page: Any) -> Any:
    return page.evaluate("""() => {
      const e = document.activeElement, r = e.getBoundingClientRect();
      const sheet = e.closest('[data-record-sheet]');
      return {tag: e.tagName, inside: Boolean(sheet),
        title: e === sheet?.querySelector('input:not([type=checkbox]), select, textarea'),
        top: r.top, bottom: r.bottom, page: window.innerHeight,
        line: document.querySelector('[data-page-frame]').getBoundingClientRect().bottom};
    }""")


def test_edit_discard_and_save_stay_where_the_person_is(page, live_server, world):  # noqa: F811
    sign_in(page, live_server, f"/clients/{world.a.pk}", (1440, 500))
    expect(page.get_by_role("button", **EDIT)).to_be_visible(timeout=SLOW)
    lengthen(page)
    page.wait_for_load_state("networkidle")
    at = scroll(page, 260)
    press(page, page.get_by_role("button", **EDIT))
    expect(page.get_by_role("button", name="Discard")).to_be_visible()
    stays(page, at)
    field = focused(page)
    assert field["tag"] in ("INPUT", "SELECT", "TEXTAREA"), field
    assert field["line"] - 1 <= field["top"] and field["bottom"] <= field["page"] + 1, field
    press(page, page.get_by_role("button", name="Discard"))
    expect(page.get_by_role("button", **EDIT)).to_be_visible()
    stays(page, at)
    press(page, page.get_by_role("button", **EDIT))
    typed = page.get_by_role("textbox", name="Tax number")
    typed.evaluate("""e => {
      const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
      set.call(e, 'T-1'); e.dispatchEvent(new Event('input', {bubbles: true}));
    }""")  # fill() would scroll to the field
    press(page, page.get_by_role("button", name="Save"))
    expect(page.get_by_role("button", **EDIT)).to_be_visible()
    stays(page, at)
    # no field in view: the title field takes the focus, the page stays
    scroll(page, 1500)
    # what is on the screen is below the record, which may grow or shrink above it
    seen = "document.querySelector('[data-spacer]').getBoundingClientRect().top"
    before = page.evaluate(seen)
    press(page, page.get_by_role("button", **EDIT))
    expect(page.get_by_role("button", name="Discard")).to_be_visible()
    page.wait_for_timeout(500)
    assert abs(page.evaluate(seen) - before) <= 2
    assert focused(page)["title"], focused(page)


def test_the_gear_and_a_button_of_the_line_never_move_the_page(page, live_server, world):  # noqa: F811
    sign_in(page, live_server, f"/clients/{world.a.pk}", (1440, 600))
    expect(page.get_by_role("button", **EDIT)).to_be_visible(timeout=SLOW)
    lengthen(page)
    page.wait_for_load_state("networkidle")  # what loads above a scrolled page moves it
    at = scroll(page, 700)
    press(page, page.locator("#record-actions button").first)
    expect(page.get_by_role("menu")).to_be_visible()
    stays(page, at)
    page.keyboard.press("ArrowDown")
    stays(page, at)
    page.keyboard.press("Escape")
    stays(page, at)
    page.get_by_role("button", **EDIT).focus()
    stays(page, at)
    page.keyboard.press("Shift+Tab")
    stays(page, at)


def test_column_heads_stick_after_the_width_changed(page, live_server, world):  # noqa: F811
    for n in range(30):
        Environment.objects.create(project=world.a1, client=world.a, name=f"t{n}", kind="staging")
    sign_in(page, live_server, f"/projects/{world.a1.pk}", (1440, 600))
    head = page.get_by_role("columnheader", name="Environment").first
    expect(head).to_be_visible(timeout=SLOW)
    for width in (1280, 1800):
        page.set_viewport_size({"width": width, "height": 600})
        page.wait_for_timeout(500)
        assert scroll(page, 700) > 500
        line = page.evaluate(TOP)
        assert abs(head.bounding_box()["y"] - line["bottom"]) <= 1, (width, line)
        scroll(page, 0)


def test_the_incidents_tab_says_what_its_time_is(page, live_server, world):  # noqa: F811
    env = world.envs["A1-stg"]
    make_incident(environment=env, subject="Burning", severity="critical")
    make_incident(
        environment=env, subject="Filling", severity="warning", event_type="agent_offline"
    )
    make_incident(
        environment=env, subject="Over", severity="critical", state="recovered",
        event_type="disk_usage_high",
    )  # fmt: skip
    sign_in(page, live_server, f"/environments/{env.pk}#tab=incidents_tab", (1440, 900))
    rows = page.locator("main li").filter(has=page.locator("a[href^='/incidents/']"))
    expect(rows).to_have_count(3, timeout=SLOW)
    # worst first: the open critical, the warning, the recovered critical
    expect(rows.nth(0)).to_contain_text("Open · Last seen: ")
    lefts = {round(a.bounding_box()["x"]) for a in rows.locator("a").all()}
    assert len(lefts) == 1, lefts
    colour = "e => getComputedStyle(e).color"
    burning, over = (rows.nth(n).get_by_text("Critical").evaluate(colour) for n in (0, 2))
    assert burning != over


def test_an_environment_card_has_status_and_type_on_one_line(page, live_server, world):  # noqa: F811
    make_incident(environment=world.envs["A1-stg"])
    sign_in(page, live_server, "/environments?view=card", (1440, 900))
    card = page.locator("[data-grid=cards] li").filter(has_text="Open incident")
    expect(card).to_be_visible(timeout=SLOW)
    status, kind = (
        card.get_by_text(word, exact=True).bounding_box() for word in ("Open incident", "Staging")
    )
    assert abs(status["y"] + status["height"] / 2 - kind["y"] - kind["height"] / 2) <= 2


def phone(page: Any, live_server: Any, path: str) -> tuple[Any, Any]:
    context = page.context.browser.new_context(
        viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True
    )
    small = context.new_page()
    sign_in(small, live_server, path, (375, 812))
    expect(small.get_by_role("button", **EDIT)).to_be_visible(timeout=SLOW)
    return context, small


def test_on_a_phone_the_line_is_measured_again_when_the_height_changes(page, live_server, world):  # noqa: F811
    context, small = phone(page, live_server, f"/clients/{world.a.pk}")
    line = small.evaluate(TOP)
    print("phone top line", line)
    small.set_viewport_size({"width": 375, "height": int(line["height"] * 5) - 20})
    expect(small.locator("[data-page-frame][data-tall]")).to_be_attached()
    context.close()


def test_on_a_phone_shift_tab_shows_the_name_of_the_field(page, live_server, world):  # noqa: F811
    context, small = phone(page, live_server, f"/clients/{world.a.pk}")
    small.get_by_role("button", **EDIT).click()
    fields = small.locator("[data-record-sheet] input:not([type=checkbox]):not([type=hidden])")
    expect(fields.first).to_be_visible()
    lengthen(small)
    scroll(small, 0)
    fields.last.focus()
    cut = []
    for _ in range(fields.count() + 4):
        small.keyboard.press("Shift+Tab")
        over = small.evaluate("""() => {
          const e = document.activeElement, label = e.labels?.[0];
          if (!label || !e.closest('[data-record-sheet]')) return null;
          const line = document.querySelector('[data-page-frame]').getBoundingClientRect().bottom;
          const top = label.getBoundingClientRect().top;
          return top < line - 1 ? [label.innerText, Math.round(line - top)] : null;
        }""")
        if over:
            cut.append(over)
    context.close()
    assert not cut
