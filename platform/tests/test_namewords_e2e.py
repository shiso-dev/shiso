"""A taken name stands at Name in plain words, and nothing typed after Edit is lost."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.outbox_helpers import committed

from .test_envlists_e2e import open_beside_the_side_list
from .test_envlists_repair_e2e import EDIT, SLOW, press, sign_in
from .test_focusback_e2e import hold, reached
from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
TAKEN = "This client already has a project with this name."
ENVIRONMENT = "**/api/v1/models/*.environment/{}"
LETTERS = "abcdefghij"


def name_field(page: Any) -> Any:
    return page.get_by_role("textbox", name="Name", exact=True)


def refused_at_name(page: Any, typed: str) -> None:
    field = name_field(page)
    expect(field).to_have_attribute("aria-invalid", "true", timeout=SLOW)
    expect(field).to_be_focused()
    expect(field).to_have_value(typed)
    expect(field).to_have_accessible_description(TAKEN)


@pytest.mark.parametrize("size", [(1440, 900), (375, 800)])
def test_a_taken_name_stands_at_name(page, live_server, world, size):  # noqa: F811
    sign_in(page, live_server, f"/projects/new?client={world.a.pk}", size)
    name_field(page).fill("A1", timeout=SLOW)
    page.wait_for_load_state("networkidle")
    page.keyboard.press("Control+s")
    refused_at_name(page, "A1")

    page.goto(f"{live_server.url}/projects/{world.a2.pk}")
    press(page, page.get_by_role("button", **EDIT))
    name_field(page).fill("A1", timeout=SLOW)
    page.keyboard.press("Control+s")
    refused_at_name(page, "A1")


@pytest.mark.parametrize("slow", [False, True])
@pytest.mark.parametrize("by", ["mouse", "keyboard"])
def test_ten_letters_typed_at_once_after_edit(page, live_server, world, by, slow):  # noqa: F811
    env = world.envs["A1-stg"]
    sign_in(page, live_server, f"/environments/{env.pk}", (1440, 900))
    edit = page.get_by_role("button", **EDIT)
    expect(edit).to_be_visible(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    held: list[Any] = []
    if slow:  # nothing more is answered: the form needs no new read
        held = hold(page, "**/api/v1/**", "GET")
    if by == "mouse":
        press(page, edit)
    else:
        edit.focus()
        page.keyboard.press("Enter")
    page.keyboard.type(LETTERS)
    expect(name_field(page)).to_have_value(env.name + LETTERS)
    expect(name_field(page)).to_be_focused()
    for read in held:
        read.continue_()
    page.unroute_all(behavior="ignoreErrors")


def test_after_edit_the_focus_is_on_name_also_a_little_scrolled(page, live_server, world):  # noqa: F811
    env = world.envs["A1-stg"]
    authenticate(page, live_server, make_admin("name-admin"))
    open_beside_the_side_list(page, live_server, env, (1440, 500))
    expect(page.get_by_role("heading", name=env.name, level=1)).to_be_visible(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    edit = page.get_by_role("button", **EDIT)
    expect(edit).to_be_visible(timeout=SLOW)
    # the page moved so far that Name ends up partly under the record's top line
    page.evaluate("""() => {
      const spacer = document.createElement('div');
      spacer.style.cssText = 'height:2000px;flex:none';
      document.querySelector('[data-page-frame]').parentElement.append(spacer);
      window.scrollTo(0, 60);
    }""")
    press(page, edit)
    expect(name_field(page)).to_be_focused()


def test_edit_opens_no_form_while_a_clicked_page_loads(page, live_server, world):  # noqa: F811
    env = world.envs["A1-stg"]
    sign_in(page, live_server, f"/projects/{world.a1.pk}?view=workspace", (1440, 900))
    edit = page.get_by_role("button", **EDIT)
    expect(edit).to_be_visible(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    held = hold(page, ENVIRONMENT.format(env.pk), "GET")
    press(page, page.locator(f'main a[href*="child={env.pk}"]'))
    reached(page, held)
    press(page, edit)
    page.keyboard.type("XYZ")
    page.wait_for_timeout(500)
    expect(name_field(page)).to_have_count(0)
    for read in held:
        read.continue_()
    page.unroute_all()
    expect(page.get_by_role("heading", name=env.name, level=1)).to_be_visible(timeout=SLOW)


def test_an_open_form_takes_no_words_while_a_clicked_page_loads(page, live_server, world):  # noqa: F811
    env = world.envs["A1-stg"]
    sign_in(page, live_server, f"/projects/{world.a1.pk}?view=workspace", (1440, 900))
    press(page, page.get_by_role("button", **EDIT))
    field = name_field(page)
    expect(field).to_be_focused(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    held = hold(page, ENVIRONMENT.format(env.pk), "GET")
    press(page, page.locator(f'main a[href*="child={env.pk}"]'))
    reached(page, held)
    expect(field).to_be_disabled()
    for read in held:
        read.continue_()
    page.unroute_all()
    expect(page.get_by_role("heading", name=env.name, level=1)).to_be_visible(timeout=SLOW)
    world.a1.refresh_from_db()
    assert world.a1.name == "A1"


def test_a_changed_form_is_saved_when_another_record_is_clicked(page, live_server, world):  # noqa: F811
    env = world.envs["A1-stg"]
    sign_in(page, live_server, f"/projects/{world.a1.pk}?view=workspace", (1440, 900))
    press(page, page.get_by_role("button", **EDIT))
    field = name_field(page)
    expect(field).to_be_focused(timeout=SLOW)
    page.keyboard.press("End")
    page.keyboard.type("x")
    page.wait_for_load_state("networkidle")
    press(page, page.locator(f'main a[href*="child={env.pk}"]'))
    expect(page.get_by_role("heading", name="A1x", level=1)).to_be_visible(timeout=SLOW)
    world.a1.refresh_from_db()
    assert world.a1.name == "A1x"
