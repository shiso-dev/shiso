"""The bell and the inbox in a real browser: the number, the menu by keyboard, opening a record,
the list, and a mention that arrives while the page is open."""

import re
from types import SimpleNamespace
from typing import Any

import pytest
from django.test import override_settings
from playwright.sync_api import Page, expect

from base.accounts.models import Grant
from base.tests.outbox_helpers import committed

from . import chatter_world as cw
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u5b_e2e import settled
from .test_web_e2e import axe, no_overflow
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


@pytest.fixture
def world() -> SimpleNamespace:
    from base.tests.m02_world import ensure_roles

    ensure_roles()
    made: SimpleNamespace = cw.build()
    return made


def told(world: Any, record: Any, body: str) -> None:
    answer = cw.post(world.amy, record, body, "note", mentions=[world.ann.pk])
    assert answer.status_code == 201, answer.content


def bell(page: Page, number: int = 0) -> Any:
    return page.get_by_role("button", name=f"Inbox, {number} unread" if number else "Inbox",
                            exact=True)  # fmt: skip


def visit(page: Page, server: Any, path: str) -> None:
    page.goto(server.url + path)
    settled(page)


def header(page: Page) -> Any:
    return page.evaluate(
        "() => [...document.querySelector('header').children].map(e => {"
        " const r = e.getBoundingClientRect(); return [r.x, r.width, r.height]; })"
    )


def test_the_menu_by_keyboard_opens_the_record_which_marks_it_read(page, live_server, world):
    authenticate(page, live_server, world.ann)
    visit(page, live_server, "/projects")
    before = header(page)
    told(world, world.a.env, "@ann please restart this server")
    told(world, world.a.project, "@ann and look at this")
    visit(page, live_server, "/projects")
    expect(bell(page, 2)).to_be_visible()
    assert header(page) == before  # the badge moves nothing
    axe(page)
    bell(page, 2).focus()
    page.keyboard.press("Enter")
    item = page.get_by_role("menuitem", name="Env a")
    expect(item).to_be_visible()
    expect(item).to_contain_text("amy: @ann please restart this server")
    expect(page.get_by_role("group", name="Unread")).to_be_visible()
    axe(page)
    page.keyboard.press("ArrowDown")
    expect(item).to_be_focused()
    page.keyboard.press("Enter")
    page.wait_for_url(re.compile(r"/projects/\d+\?.*child=|/environments/\d+"))
    settled(page)
    expect(page.get_by_text("please restart this server").first).to_be_visible()
    expect(bell(page, 1)).to_be_visible()
    bell(page, 1).click()
    page.get_by_role("menuitem", name="Mark all read").click()
    expect(bell(page)).to_be_visible()


def test_the_inbox_filters_marks_ticked_rows_and_opens_a_record(page, live_server, world):
    for number in range(3):
        told(world, world.a.env, f"note {number}")
    told(world, world.a.client, "about the client")
    authenticate(page, live_server, world.ann)
    visit(page, live_server, "/projects")
    bell(page, 4).click()
    page.get_by_role("menuitem", name="View all").click()
    page.wait_for_url("**/inbox")
    settled(page)
    expect(page.get_by_role("heading", level=1, name="Inbox")).to_be_visible()
    rows = page.locator("main").get_by_role("row")
    expect(rows).to_have_count(5)
    axe(page)
    no_overflow(page, 375)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_role("row").filter(has_text="note 1").locator("label").first.click()
    page.get_by_role("button", name="Mark as read").click()
    expect(bell(page, 3)).to_be_visible()
    visit(page, live_server, "/inbox?filter=unread")
    expect(rows).to_have_count(4)
    page.get_by_role("link", name="Client a").click()
    page.wait_for_url(re.compile(r"/clients/\d+"))
    settled(page)
    trail = page.get_by_role("navigation", name="Breadcrumb")
    # the page one came from, the filtered Inbox, is the parent; the Inbox itself is behind "…"
    expect(trail.get_by_role("link", name="Unread")).to_have_attribute(
        "href", "/inbox?filter=unread"
    )
    trail.get_by_role("button", name="Earlier pages").click()
    expect(page.get_by_role("menuitem", name="Inbox")).to_be_visible()
    page.keyboard.press("Escape")
    expect(bell(page, 2)).to_be_visible()


def test_ten_long_messages_fit_the_badge_and_the_inbox(page, live_server, world):
    type(world.a.project).objects.filter(pk=world.a.project.pk).update(
        name="Warehouse and point of sale for the northern branches"
    )
    for _ in range(10):
        told(world, world.a.env, "the nightly copy stopped after the disk filled up, " * 4)
    authenticate(page, live_server, world.ann)
    page.set_viewport_size({"width": 1280, "height": 900})
    visit(page, live_server, "/inbox")
    number = bell(page, 10).get_by_text("10", exact=True)
    icon = bell(page, 10).locator("svg")
    assert number.bounding_box()["height"] <= icon.bounding_box()["height"]  # one line
    state = page.get_by_role("columnheader", name="State").bounding_box()
    assert state["x"] + state["width"] <= 1280


def test_a_page_of_a_person_without_access_shows_nothing(page, live_server, world):
    told(world, world.a.client, "secret plan")
    Grant.objects.filter(user=world.ann).update(client=None, environment=world.a.env)
    authenticate(page, live_server, world.ann)
    visit(page, live_server, "/inbox")
    expect(bell(page)).to_be_visible()
    expect(page.get_by_text("No notifications yet.")).to_be_visible()
    assert "secret" not in page.content() and "Client a" not in page.locator("main").inner_text()


def test_a_mention_arrives_in_an_open_page_and_reading_it_reaches_the_other(
    monkeypatch, page, live_server, world
):
    from mail import live

    # Four times the longest wait below: a poll that only ran out cannot bring the news in time,
    # and an idle page asks nothing else. What arrives was brought by the bus.
    monkeypatch.setattr(live, "POLL_SECONDS", 60.0)
    with override_settings(ROOT_URLCONF="tests.live_in_web_urls", SHISO_LIVE=True):
        authenticate(page, live_server, world.ann)
        visit(page, live_server, "/projects")
        other = page.context.browser.new_page()
        authenticate(other, live_server, world.ann)
        visit(other, live_server, f"/environments/{world.a.env.pk}")
        told(world, world.a.project, "arrives")
        expect(bell(page, 1)).to_be_visible(timeout=15_000)
        expect(bell(other, 1)).to_be_visible(timeout=15_000)
        bell(page, 1).click()
        page.get_by_role("menuitem", name="Mark all read").click()
        expect(bell(other)).to_be_visible(timeout=15_000)
        told(world, world.a.env, "shown in the open record")  # it is open in the other window
        expect(other.get_by_text("shown in the open record")).to_be_visible(timeout=15_000)
        expect(bell(page)).to_be_visible(timeout=15_000)
        # A poll that only now begins to wait misses the wake below. `monkeypatch` stands first, so
        # this holds until the page fixture has seen the last request end.
        monkeypatch.setattr(live, "POLL_SECONDS", 0.2)
        for each in (page, other):
            each.goto("about:blank")
        live.wake([world.ann.pk])  # ends the polls the closed pages left behind


def test_long_names_and_texts_hide_neither_the_environment_nor_view_all(page, live_server, world):
    env, project = world.a.env, world.a.project
    type(project).objects.filter(pk=project.pk).update(name="Al Noor Trading ERP and Warehouse")
    type(env).objects.filter(pk=env.pk).update(name="Production")
    env.refresh_from_db()
    for number in range(8):
        told(world, env, f"@ann the disk is nearly full and no backup ended in time, {number} " * 3)
    authenticate(page, live_server, world.ann)
    page.set_viewport_size({"width": 1280, "height": 900})
    visit(page, live_server, "/inbox")
    name = page.get_by_role("link", name="Al Noor Trading ERP and Warehouse / Production").first
    assert name.evaluate(
        "e => { const cell = e.closest('td'), text = document.createRange();"
        " text.selectNodeContents(e);"
        " return text.getBoundingClientRect().right <= cell.getBoundingClientRect().right; }"
    )
    page.set_viewport_size({"width": 375, "height": 700})
    visit(page, live_server, "/inbox")
    bell(page, 8).click()
    expect(page.get_by_role("menuitem", name="View all")).to_be_in_viewport(ratio=1)
