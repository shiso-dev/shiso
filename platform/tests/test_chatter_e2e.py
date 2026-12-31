"""The chatter in a real browser: where it sits, who can be mentioned, posting, editing the record
beside it, and Clear history with the number the person saw."""

import re
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.tests.invitations_grants_helpers import make_user
from base.tests.outbox_helpers import committed
from base.tracking import track

from . import chatter_world as cw
from .test_u4a_e2e import authenticate
from .test_u5b_e2e import settled
from .test_web_e2e import axe, no_overflow
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


@pytest.fixture(autouse=True)
def browser_errors(page: Page) -> Iterator[None]:
    """No error in the browser, but for the refusal (409) that one test asks for."""
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    yield
    expected = ("409 (Conflict)", "ViewTransition opt-in disabled")
    assert [e for e in errors if not any(words in e for words in expected)] == []


@pytest.fixture
def world() -> SimpleNamespace:
    from base.tests.m02_world import ensure_roles

    ensure_roles()
    made: SimpleNamespace = cw.build()
    return made


def history(page: Page) -> Any:
    return page.get_by_role("region", name="Record history", exact=True)


def visit(page: Page, server: Any, path: str) -> None:
    page.goto(server.url + path)
    settled(page)


def beside(page: Page) -> bool:
    sheet = page.locator("article").first.locator("[class*=sheet]").first.bounding_box()
    chatter = history(page).bounding_box()
    assert sheet and chatter
    panel = page.locator("[data-page-frame]").bounding_box()
    assert panel and abs(panel["x"] - sheet["x"]) < 2
    wide = chatter["x"] >= sheet["x"] + sheet["width"]
    # the page's head ends at the page's edge (0254); the sheet keeps its own widest, 1400 px,
    # and the chatter beside it fills the rest
    edge = page.locator("main").evaluate(
        "e => e.getBoundingClientRect().right - parseFloat(getComputedStyle(e).paddingRight)"
    )
    # beside a side list the sheet has no widest: it ends where the page's head does
    aside = page.locator("[data-workspace-content]").count()
    if aside:
        edge = sheet["x"] + sheet["width"]
    assert abs(panel["x"] + panel["width"] - edge) < 2
    if wide:
        assert abs(chatter["y"] - sheet["y"]) < 2
        assert abs(chatter["x"] + chatter["width"] - edge) < 2
    else:
        assert chatter["y"] >= sheet["y"] + sheet["height"]
        widest = panel["width"] if aside else min(panel["width"], 1400)
        assert abs(sheet["width"] - widest) < 2
    return bool(wide)


def test_the_chatter_sits_beside_the_form_from_1534_px_and_below_it_otherwise(
    page, live_server, world
):
    authenticate(page, live_server, world.admin)
    visit(page, live_server, f"/projects/{world.a.project.pk}")
    expect(history(page)).to_be_visible()
    expect(page.get_by_role("heading", name="Activity")).to_have_count(0)
    for width, wide in ((1800, True), (1534, True), (1533, False), (1440, False), (1280, False)):
        no_overflow(page, width)
        assert beside(page) is wide, width
        # the form keeps its two columns of six
        columns = page.locator("[data-grid=form]").first.evaluate(
            "e => getComputedStyle(e).gridTemplateColumns.split(' ').length"
        )
        assert columns == 12, width
    no_overflow(page, 360)
    page.set_viewport_size({"width": 1800, "height": 900})
    # in a workspace it is below, and a new record has the card with its buttons off
    visit(page, live_server, f"/projects/{world.a.project.pk}?view=workspace")
    expect(history(page)).to_be_visible()
    assert not beside(page)
    visit(page, live_server, "/clients/new")
    expect(history(page).get_by_role("button", name="Send message")).to_be_disabled()


def test_a_person_of_one_client_mentions_only_that_clients_people_and_posts_by_keyboard(
    page, live_server, world
):
    world.amy.first_name, world.amy.last_name = "Amy", "Adams"
    world.amy.save()
    track(world.amy, world.admin)
    cw.post(world.admin, world.a.client, "from the boss")
    authenticate(page, live_server, world.ann)
    visit(page, live_server, f"/clients/{world.a.client.pk}")
    chatter = history(page)
    boss = chatter.get_by_role("article").filter(has_text="from the boss")
    expect(boss).to_be_visible()
    expect(boss.get_by_role("button")).to_have_count(0)  # somebody else's
    if page.get_by_role("button", name="Record actions", exact=True).count():
        page.get_by_role("button", name="Record actions", exact=True).click()
        expect(page.get_by_role("menuitem", name="Clear history")).to_have_count(0)
        page.keyboard.press("Escape")

    chatter.get_by_role("button", name="Send message", exact=True).focus()
    page.keyboard.press("Enter")
    expect(chatter.get_by_role("textbox")).to_be_focused()
    page.keyboard.type("Look at this @")
    options = page.get_by_role("option")
    expect(options.filter(has_text="Amy Adams")).to_be_visible()
    expect(options.filter(has_text="bob")).to_have_count(0)
    axe(page)
    page.keyboard.type("am")
    expect(options).to_have_count(1)
    page.keyboard.press("Enter")
    expect(chatter.get_by_role("textbox")).to_have_value("Look at this @Amy Adams ")
    page.keyboard.press("Tab")
    expect(chatter.get_by_role("button", name="Send", exact=True)).to_be_focused()
    page.keyboard.press("Enter")
    mine = chatter.get_by_role("article").filter(has_text="Look at this @Amy Adams")
    expect(mine).to_be_visible()
    expect(page.get_by_role("status").filter(has_text="Message sent.")).to_have_count(1)
    posted = cw.entries(world.a.client).get(body__startswith="Look")
    assert cw.notified(posted.pk) >= {"amy"}
    # react-aria reads "busy" out for some seconds, by the name of a button that has gone
    expect(page.locator("[data-live-announcer] [role=img]")).to_have_count(0, timeout=10_000)
    page.evaluate("scrollTo(0, 0)")  # a button half under the top bar counts as too small
    axe(page)

    mine.get_by_role("button", name="Edit message", exact=True).click()
    chatter.get_by_role("textbox").fill("Look at that")
    chatter.get_by_role("button", name="Save", exact=True).click()
    changed = chatter.get_by_role("article").filter(has_text="Look at that")
    expect(changed).to_contain_text("edited")
    changed.get_by_role("button", name="Delete message", exact=True).click()
    page.get_by_role("dialog").get_by_role("button", name="Delete", exact=True).click()
    expect(changed).to_have_count(0)
    expect(chatter.get_by_role("button", name="Send message", exact=True)).to_be_focused()


def test_a_person_of_one_environment_has_its_chatter_and_not_its_clients(page, live_server, world):
    from base.accounts.models import Grant, Role

    person = make_user("one-environment")
    role = Role.objects.get(key="developer")
    Grant.objects.create(user=person, role=role, environment=world.a.env)
    cw.post(world.admin, world.a.client, "about another project")
    authenticate(page, live_server, person)
    page.set_viewport_size({"width": 1800, "height": 1000})
    for path in (f"/clients/{world.a.client.pk}", f"/projects/{world.a.project.pk}"):
        visit(page, live_server, path)
        expect(page.locator("article [class*=sheet]").first).to_be_visible()
        expect(history(page)).to_have_count(0)
        # no empty column either: the form is laid out as one without a chatter
        expect(page.locator("[class*=withChatter]")).to_have_count(0)
    visit(page, live_server, f"/environments/{world.a.env.pk}")
    chatter = history(page)
    chatter.get_by_role("button", name="Log note", exact=True).click()
    chatter.get_by_role("textbox").fill("sent by key")
    chatter.get_by_role("textbox").press("Control+Enter")
    expect(chatter.get_by_role("article").filter(has_text="sent by key")).to_be_visible()


def test_an_unsent_note_survives_editing_the_record_and_the_change_appears(
    page, live_server, world
):
    authenticate(page, live_server, world.admin)
    visit(page, live_server, f"/clients/{world.a.client.pk}")
    chatter = history(page)
    chatter.get_by_role("button", name="Log note", exact=True).click()
    chatter.get_by_role("textbox").fill("half written")
    page.get_by_role("button", name="Edit", exact=True).click()
    expect(chatter.get_by_role("textbox")).to_have_value("half written")
    page.get_by_role("textbox", name=re.compile("^Name")).fill("Client renamed")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(chatter.get_by_text("Name: Client a → Client renamed")).to_be_visible()
    chatter.locator("input[type=file]").set_input_files(
        [
            {"name": "shot.png", "mimeType": "image/png", "buffer": cw.PNG},
            {"name": "logo.svg", "mimeType": "image/svg+xml", "buffer": cw.SVG},
        ]
    )
    chatter.get_by_role("button", name="Log", exact=True).click()
    note = chatter.get_by_role("article").filter(has_text="half written")
    expect(note).to_have_attribute("data-kind", "note")
    for theme in ("light", "dark"):
        page.emulate_media(color_scheme=theme)
        page.evaluate("scrollTo(0, 0)")
        expect(page.locator("[data-live-announcer] [role=img]")).to_have_count(0, timeout=10_000)
        axe(page)
    # the picture is drawn, the SVG only downloads
    expect(note.get_by_role("img")).to_have_count(1)
    with page.expect_download() as saved:
        note.get_by_role("link", name="logo.svg", exact=True).click()
    assert saved.value.suggested_filename == "logo.svg"


def test_clear_history_sends_the_number_shown_and_asks_again_when_it_changed(
    page, live_server, world
):
    from fleet.agents.models import Host

    host = Host.objects.create(name="web-01", created_by=world.admin)
    track(host, world.admin)
    cw.post(world.admin, host, "one")
    authenticate(page, live_server, world.admin)
    visit(page, live_server, f"/hosts/{host.pk}")
    expect(history(page).get_by_role("article")).to_have_count(2)
    page.get_by_role("button", name="Record actions", exact=True).click()
    page.get_by_role("menuitem", name="Clear history", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("heading", name="Clear the history of web-01?")).to_be_visible()
    expect(dialog).to_contain_text("2 entries and their files are deleted for good.")
    axe(page)
    cw.post(world.admin, host, "meanwhile")
    dialog.get_by_role("button", name="Clear history", exact=True).click()
    expect(dialog).to_contain_text("3 entries and their files are deleted for good.")
    assert cw.entries(host).count() == 3
    dialog.get_by_role("button", name="Clear history", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(history(page)).to_contain_text("Nobody has posted here yet.")
    expect(
        page.get_by_role("status").filter(has_text="The history of web-01 was cleared.")
    ).to_have_count(1)
    assert cw.entries(host).count() == 0
