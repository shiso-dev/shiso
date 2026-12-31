"""A taken name stands at Name in plain words, and nothing typed after Edit is lost."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.outbox_helpers import committed
from source.models import Repository

from .test_envlists_repair_e2e import EDIT, SLOW, press, sign_in
from .test_focusback_e2e import hold, reached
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


# scrollY in every frame of the first 3 seconds after Edit
WATCH = """() => { window.__y = [scrollY]; const start = performance.now();
  const frame = () => { window.__y.push(scrollY);
    if (performance.now() - start < 3000) requestAnimationFrame(frame) };
  requestAnimationFrame(frame) }"""
# the field with the focus; "seen" is in sight as a whole, with the word that stands over it
FOCUS = """() => { const line = document.querySelector('[data-page-frame]')
    .getBoundingClientRect().bottom;
  const seen = e => (e.closest('[data-title-stack]') ?? e.labels?.[0] ?? e)
    .getBoundingClientRect().top >= line && e.getBoundingClientRect().top >= line &&
    e.getBoundingClientRect().bottom <= innerHeight;
  const all = [...document.querySelectorAll('main form input:not([type=checkbox]), main select')];
  const now = document.activeElement;
  return { field: all.includes(now), title: now === all[0], seen: seen(now),
    any: all.some(seen) } }"""


@pytest.mark.parametrize("record", ["client", "project", "repository"])
def test_edit_on_a_title_half_under_the_line(page, live_server, world, record):  # noqa: F811
    if record == "repository":
        url = "https://github.com/a/b.git"
        made = Repository.objects.create(project=world.a1, address=url)
        address = f"/repositories/{made.pk}"
    else:
        address = f"/clients/{world.a.pk}" if record == "client" else f"/projects/{world.a1.pk}"
    sign_in(page, live_server, address, (1440, 500))
    edit = page.get_by_role("button", **EDIT)
    expect(edit).to_be_visible(timeout=SLOW)
    page.wait_for_load_state("networkidle")
    page.evaluate("""() => {
      const line = document.querySelector('[data-page-frame]').getBoundingClientRect().bottom;
      const title = document.querySelector('[data-title-stack]').getBoundingClientRect().top;
      window.scrollTo(0, title + scrollY - line + 12);
    }""")
    page.wait_for_timeout(300)
    before = page.evaluate("scrollY")
    page.evaluate(WATCH)
    press(page, edit)
    expect(page.get_by_role("button", name="Discard changes")).to_be_visible(timeout=SLOW)
    page.wait_for_timeout(3200)
    moved = [y for y in page.evaluate("window.__y") if abs(y - before) > 40]
    assert not moved, (before, moved[0], moved[-1])
    now = page.evaluate(FOCUS)
    assert now["field"], now
    assert now["seen"] or (not now["any"] and now["title"]), now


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
