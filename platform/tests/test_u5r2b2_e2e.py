# ruff: noqa: E501  (the page scripts are one JavaScript line per statement)
"""U5r2b2b in the built browser app: the error dialog (full and plain), the routing table, the
catch-all, and noise that must never open a dialog. Server failures are forced in-process with
monkeypatch (live_server is the same process); the shipped bundle has no route or button that
raises. The render error is forced through page.route (a record payload a renderer cannot draw)."""

import json
import re
from typing import Any

import pytest
from playwright.sync_api import Page, expect
from rest_framework.exceptions import APIException, PermissionDenied

from base.tenancy.api import EnvironmentSerializer
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_u5r2a_e2e import BOTH, look
from .test_web_e2e import ROOT, axe
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
CAPTURES = ROOT / ".tmp/u5r2b2/captures"
ENV_API = re.compile(r"/api/v1/models/tenancy.environment/\d+$")


class Conflict(APIException):
    status_code = 409
    default_detail = "Another change got there first. Reload and try again."


def boom(self: Any, *args: Any, **kwargs: Any) -> None:
    raise RuntimeError("forced failure with password=hunter2")


def refuse(self: Any, *args: Any, **kwargs: Any) -> None:
    raise PermissionDenied("Only the project owner may rename this environment.")


def clash(self: Any, *args: Any, **kwargs: Any) -> None:
    raise Conflict()


def open_editor(
    page: Page, live_server: Any, ui_world: Any, scheme: str = "light", width: int = 1280
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, scheme, width)
    env = ui_world["prod"]
    page.goto(f"{live_server.url}/environments/{env.pk}")
    settled(page)
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("textbox", name="Name", exact=True).fill("Renamed by the test")
    return env


def save(page: Page) -> None:
    page.get_by_role("button", name="Save changes", exact=True).click()


def snap(page: Page, name: str, scheme: str, width: int) -> None:
    CAPTURES.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(CAPTURES / f"{name}-{scheme}-{width}.png"), full_page=True)


def one_place(page: Page) -> None:
    """One dialog, no toast, no banner, no inline alert beside it."""
    expect(page.get_by_role("dialog")).to_have_count(1)
    expect(page.locator("[class*=toast]")).to_have_count(0)
    expect(page.get_by_text("Can't reach SHISO")).to_have_count(0)


@pytest.mark.parametrize("scheme,width", BOTH)
def test_a_forced_500_opens_the_full_dialog_with_the_id_and_the_traceback(
    page, live_server, ui_world, monkeypatch, scheme, width
):
    monkeypatch.setattr(EnvironmentSerializer, "update", boom)
    open_editor(page, live_server, ui_world, scheme, width)
    save(page)
    dialog = page.get_by_role("dialog", name="Something went wrong")
    expect(dialog).to_be_visible()
    one_place(page)
    text = dialog.inner_text()
    ident = re.search(r"Error ID\s+(\S+)", text)
    assert ident, text
    assert "RuntimeError" not in text  # collapsed: the traceback is not read out yet
    snap(page, "full-collapsed", scheme, width)
    axe(page)
    details = dialog.get_by_role("button", name="See technical details")
    expect(details).to_have_attribute("aria-expanded", "false")
    details.click()
    expect(details).to_have_attribute("aria-expanded", "true")
    expect(dialog).to_contain_text("RuntimeError")
    expect(dialog).to_contain_text("PATCH /api/v1/models/tenancy.environment/")
    expect(dialog).to_contain_text("Status500")
    assert "hunter2" not in dialog.inner_text()  # the scrubbed copy only
    snap(page, "full-expanded", scheme, width)
    axe(page)
    # Copy details puts everything on the clipboard as plain text
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    dialog.get_by_role("button", name="Copy details").click()
    copied = page.evaluate("navigator.clipboard.readText()")
    assert f"Error ID: {ident.group(1)}" in copied and "RuntimeError" in copied
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog", name="Something went wrong")).to_have_count(0)
    # the person's edit is still in the form
    expect(page.get_by_role("textbox", name="Name", exact=True)).to_have_value(
        "Renamed by the test"
    )


def test_a_token_style_500_shows_the_id_and_no_empty_details(page, live_server, ui_world):
    open_editor(page, live_server, ui_world)
    page.route(
        ENV_API,
        lambda route: (
            route.fulfill(
                status=500,
                content_type="application/json",
                body=json.dumps(
                    {"error_id": "tok-ONLY-id-1", "detail": "The server hit a problem."}
                ),
            )
            if route.request.method == "PATCH"
            else route.continue_()
        ),
    )
    save(page)
    dialog = page.get_by_role("dialog", name="Something went wrong")
    expect(dialog).to_contain_text("tok-ONLY-id-1")
    expect(dialog).to_contain_text("The server hit a problem.")
    expect(dialog.get_by_role("button", name="See technical details")).to_have_count(0)
    expect(dialog.locator("pre")).to_have_count(0)
    snap(page, "full-id-only", "light", 1280)
    axe(page)


@pytest.mark.parametrize("scheme,width", BOTH)
@pytest.mark.parametrize(
    "patched,title,message",
    [
        (refuse, "Not allowed", "Only the project owner may rename this environment."),
        (clash, "Could not do that", "Another change got there first."),
    ],
)
def test_a_403_or_409_refusal_is_the_plain_dialog_without_a_traceback(
    page, live_server, ui_world, monkeypatch, scheme, width, patched, title, message
):
    monkeypatch.setattr(EnvironmentSerializer, "update", patched)
    open_editor(page, live_server, ui_world, scheme, width)
    save(page)
    dialog = page.get_by_role("dialog", name=title)
    expect(dialog).to_contain_text(message)
    one_place(page)
    expect(dialog.get_by_role("button", name="See technical details")).to_have_count(0)
    expect(dialog.get_by_text("Error ID")).to_have_count(0)
    expect(dialog.get_by_role("button", name="Close")).to_have_count(2)  # header icon and footer
    # a plain refusal does not repeat its title in its message
    assert title.lower() not in dialog.locator("p").first.inner_text().lower()
    if title == "Not allowed":
        snap(page, "plain", scheme, width)
        axe(page)
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)


def test_a_400_with_field_errors_stays_on_the_fields_and_opens_no_dialog(
    page, live_server, ui_world
):
    open_editor(page, live_server, ui_world)
    page.get_by_role("textbox", name="Name", exact=True).fill("")
    save(page)
    expect(page.locator("[aria-invalid=true]").first).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)


def test_a_second_error_replaces_the_dialog_and_never_stacks(
    page, live_server, ui_world, monkeypatch
):
    monkeypatch.setattr(EnvironmentSerializer, "update", refuse)
    open_editor(page, live_server, ui_world)
    save(page)
    expect(page.get_by_role("dialog", name="Not allowed")).to_be_visible()
    monkeypatch.setattr(EnvironmentSerializer, "update", boom)
    page.keyboard.press("Escape")
    save(page)
    expect(page.get_by_role("dialog", name="Something went wrong")).to_be_visible()
    # two failures while one dialog is open: still one dialog
    page.evaluate("""() => { for (let i = 0; i < 3; i++)
      Promise.reject(Object.assign(new Error('late'), { name: 'Error' })); }""")
    expect(page.get_by_role("dialog")).to_have_count(1)


def test_a_render_error_shows_the_boundary_not_a_blank_page_and_opens_the_dialog(
    page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 1280)

    def poisoned(route: Any) -> None:
        response = route.fetch()
        data = response.json()
        # a view description without its form: the record renderer reads it and throws
        data["form"] = None
        route.fulfill(response=response, body=json.dumps(data))

    page.route(re.compile(r"/api/v1/views/"), poisoned)
    page.goto(f"{live_server.url}/environments/{ui_world['prod'].pk}")
    expect(page.get_by_role("heading", name="This page did not load")).to_be_visible()
    expect(page.get_by_role("link", name="Open Attention")).to_be_visible()
    dialog = page.get_by_role("dialog", name="Something went wrong")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text("Error ID")).to_have_count(0)  # a front-end error has no server ID
    dialog.get_by_role("button", name="See technical details").click()
    expect(dialog).to_contain_text("Page")
    expect(dialog.locator("pre")).to_contain_text("Error")
    snap(page, "render-error", "light", 1280)
    axe(page)


def test_a_quick_double_pointer_drill_in_opens_no_dialog(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    look(page, "light", 1280)
    page.add_init_script("""window.__rejections = [];
      addEventListener('unhandledrejection', e => window.__rejections.push(String(e.reason && e.reason.name)));""")
    for _ in range(3):
        page.goto(f"{live_server.url}/clients")
        settled(page)
        link = page.get_by_role("link", name="Acme Trading").first
        link.dblclick(delay=10)  # two pointer clicks: the second skips the running transition
        page.wait_for_timeout(600)
        settled(page)
        expect(page.get_by_role("dialog")).to_have_count(0)
    print("unhandled rejections seen:", page.evaluate("window.__rejections"))
    # what a skipped view transition and an aborted fetch reject with is noise, never a dialog
    page.evaluate("""() => {
      Promise.reject(new DOMException("Transition was skipped", "AbortError"));
      Promise.reject(new DOMException("The user aborted a request.", "AbortError"));
    }""")
    page.wait_for_timeout(300)
    expect(page.get_by_role("dialog")).to_have_count(0)
    # and a real one still is: the catch-all is wired
    page.evaluate('() => { Promise.reject(new Error("nobody caught this")); }')
    expect(page.get_by_role("dialog", name="Something went wrong")).to_be_visible()
