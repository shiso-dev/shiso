"""U4b A/B browser proofs; later phases extend these journeys."""

import gzip
import json
from pathlib import Path

import pytest
from playwright.sync_api import expect

from base.accounts.models import User
from base.tenancy.models import Client
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import axe, no_overflow
from .test_web_e2e import page as page
from .ui_gates import FIRST_SCREEN_JS_MAX

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = Path(__file__).resolve().parents[2] / ".tmp/u4b"


@pytest.fixture(autouse=True)
def browser_errors(page):
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def console(message):
        if message.type != "error" or "ViewTransition opt-in disabled" in message.text:
            return
        # The validation journey deliberately submits one invalid client form.
        if (
            message.text
            == "Failed to load resource: the server responded with a status of 400 (Bad Request)"
            and message.location.get("url", "").endswith(
                ("/api/v1/models/tenancy.client/", "/api/v1/models/sample_extension.notebook/")
            )
        ):
            return
        errors.append(message.text)

    page.on("console", console)
    yield
    assert errors == []


def test_client_create_validation_edit_and_delete(page, live_server, ui_world):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.goto(f"{live_server.url}/clients")
    page.get_by_role("button", name="New client", exact=True).click()
    name = page.get_by_role("textbox", name="Name", exact=True)
    slug = page.get_by_role("textbox", name="Short name", exact=True)
    expect(name).to_be_visible()
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(name).to_have_attribute("aria-invalid", "true")
    expect(name).to_be_focused()
    expect(page.get_by_role("alert")).to_contain_text("This field may not be blank.")
    axe(page)
    page.screenshot(path=str(ARTIFACTS / "client-validation-1280.png"), full_page=True)
    name.fill("Browser client")
    slug.fill("u4b-browser-client")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_role("heading", name="Browser client", level=1, exact=True)).to_be_visible()
    assert Client.objects.filter(slug="u4b-browser-client").exists()
    page.get_by_role("button", name="Edit", exact=True).click()
    name.fill("Browser client edited")
    for width in (1280, 320):
        no_overflow(page, width)
        axe(page)
        page.screenshot(path=str(ARTIFACTS / f"client-edit-{width}.png"), full_page=True)
    page.set_viewport_size({"width": 1280, "height": 900})
    # Closing the tab keeps the browser prompt; leaving inside the app saves first (0122).
    with page.expect_event("dialog") as reload_prompt:
        page.evaluate("setTimeout(() => location.reload(), 0)")
    assert reload_prompt.value.type == "beforeunload"
    reload_prompt.value.dismiss()
    expect(name).to_have_value("Browser client edited")
    page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Clients", exact=True
    ).click()
    expect(page.get_by_role("link", name="Browser client edited", exact=True)).to_be_visible()
    assert Client.objects.get(slug="u4b-browser-client").name == "Browser client edited"
    page.get_by_role("link", name="Browser client edited", exact=True).click()
    expect(page.get_by_role("heading", name="Browser client edited", exact=True)).to_be_visible()
    opener = page.get_by_role("button", name="Record actions", exact=True)
    opener.click()
    page.get_by_role("menuitem", name="Delete", exact=True).click()
    dialog = page.get_by_role("dialog", name="Delete Browser client edited?", exact=True)
    expect(dialog).to_be_visible()
    axe(page)
    page.screenshot(path=str(ARTIFACTS / "client-delete-dialog-1280.png"), full_page=True)
    page.keyboard.press("Escape")
    expect(opener).to_be_focused()
    opener.click()
    page.get_by_role("menuitem", name="Delete", exact=True).click()
    dialog.get_by_role("button", name="Delete", exact=True).click()
    expect(page.get_by_role("heading", name="Clients", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Browser client edited", exact=True)).to_have_count(0)
    assert not Client.objects.filter(slug="u4b-browser-client").exists()


def test_client_deactivate_and_reactivate_act_on_the_client(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    acme = Client.objects.get(slug="u4a-acme")
    page.goto(f"{live_server.url}/clients/{acme.pk}")
    page.get_by_role("button", name="Record actions", exact=True).click()
    page.get_by_role("menuitem", name="Deactivate", exact=True).click()
    page.get_by_role("dialog").get_by_role("button", name="Deactivate", exact=True).click()
    expect(
        page.get_by_role("status").filter(has_text="Acme Trading was deactivated")
    ).to_be_visible()
    # The dialog closes after the verb and its refresh, then pops its history entry
    # (history.go(-1)); a goto before that is aborted (net::ERR_ABORTED).
    expect(page.get_by_role("dialog")).to_have_count(0)
    settled(page)
    acme.refresh_from_db()
    assert not acme.is_active
    assert not User.objects.filter(is_active=False).exists()
    page.goto(f"{live_server.url}/clients")
    expect(page.get_by_role("link", name="Beta Foods", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Acme Trading", exact=True)).to_have_count(0)
    page.goto(f"{live_server.url}/clients/{acme.pk}")
    page.get_by_role("button", name="Reactivate", exact=True).click()
    expect(page.get_by_role("button", name="Reactivate", exact=True)).to_have_attribute(
        "aria-disabled", "true"
    )
    acme.refresh_from_db()
    assert acme.is_active


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_visual_fixes_and_first_screen(page, live_server, ui_world, role):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"][role])
    scripts: set[str] = set()
    page.on(
        "request",
        lambda request: scripts.add(request.url) if request.resource_type == "script" else None,
    )
    page.goto(f"{live_server.url}/environments")
    expect(page.get_by_role("link", name="Acme ERP / Production", exact=True)).to_be_visible()
    sizes = {
        url.split("/static/")[-1]: len(
            gzip.compress(page.request.get(url).body(), compresslevel=6, mtime=0)
        )
        for url in scripts
    }
    assert sum(sizes.values()) <= FIRST_SCREEN_JS_MAX
    assert not any(
        chunk in url
        for url in scripts
        for chunk in ("RecordForm", "ConfirmDialog", "DialogForm", "ReferencePicker", "LineTable")
    )
    (ARTIFACTS / f"javascript-{role}.json").write_text(
        json.dumps({"gzip_bytes": sum(sizes.values()), "scripts": sizes}, indent=2)
    )
    page.goto(f"{live_server.url}/environments/{ui_world['prod'].pk}")
    # Under its project crumb the title drops the project's name (decision 0122), and the stage
    # badge that would say the title again is not drawn: the word appears once.
    heading = page.get_by_role("heading", name="Production", exact=True)
    expect(heading.locator("..").get_by_text("Production", exact=True)).to_have_count(1)
    for width in (1280, 320):
        no_overflow(page, width)
        axe(page)
        page.screenshot(
            path=str(ARTIFACTS / f"environment-title-{role}-{width}.png"), full_page=True
        )
    page.goto(f"{live_server.url}/operations/{ui_world['operations'][0].pk}")
    expect(page.get_by_role("list", name="Progress")).to_be_visible()
    assert not page.get_by_role("heading", level=1).inner_text().endswith(".")
    assert page.get_by_role("list", name="Progress").get_by_role("listitem").count() == 4
    expect(page.get_by_role("tabpanel").locator("dt")).to_have_count(0)
    for width in (1280, 320):
        no_overflow(page, width)
        axe(page)
        page.screenshot(
            path=str(ARTIFACTS / f"operation-progress-{role}-{width}.png"), full_page=True
        )
