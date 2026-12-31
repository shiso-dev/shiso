"""U4a real-browser journeys use committed scope fixtures and the built Django shell."""

import gzip
import json
import re
import time
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.signals import user_logged_out
from django.test import Client as WebClient
from playwright.sync_api import expect

from base.accounts.models import Grant, Role, User
from base.accounts.services import mfa_enrolment_required
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.mfa_helpers import add_totp
from base.tests.outbox_helpers import committed
from fleet.operations import services

from .test_web_e2e import axe, no_overflow, sign_out
from .test_web_e2e import page as page
from .ui_gates import FIRST_SCREEN_JS_MAX

pytestmark = [pytest.mark.e2e, committed]
ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / ".tmp/u4a"


@pytest.fixture(autouse=True)
def browser_errors(page):
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "console",
        lambda message: (
            errors.append(message.text)
            if message.type == "error" and "ViewTransition opt-in disabled" not in message.text
            else None
        ),
    )
    yield
    assert errors == []


@pytest.fixture
def ui_world():
    ensure_roles()
    admin = make_admin("u4a-administrator")
    client = Client.objects.create(name="Acme Trading", slug="u4a-acme")
    project = Project.objects.create(name="Acme ERP", client=client)
    prod = Environment.objects.create(
        project=project, client=client, name="Acme ERP / Production", kind="production"
    )
    envs = [
        Environment.objects.create(
            project=project, client=client, name=f"Acme ERP / Staging {index:02}", kind="staging"
        )
        for index in range(28)
    ]
    hidden_client = Client.objects.create(name="Beta Foods", slug="u4a-beta")
    hidden_project = Project.objects.create(name="Beta ERP", client=hidden_client)
    Environment.objects.create(
        project=hidden_project,
        client=hidden_client,
        name="Beta ERP / Production",
        kind="production",
    )
    users = {"administrator": admin}
    for role in ("developer", "functional_consultant"):
        user = User.objects.create(username=f"u4a-{role}")
        add_totp(user)
        Grant.objects.create(user=user, role=Role.objects.get(key=role), client=client)
        users[role] = user
    operations = [
        services.create_operation(
            admin,
            action_type="noop.echo",
            action_version=1,
            targets=[{"type": "environment", "id": envs[0].pk}],
            arguments={"message": "Browser proof"},
            idempotency_key=f"u4a-operation-{index}",
        )[0]
        for index in range(3)
    ]
    return {"users": users, "envs": envs, "prod": prod, "operations": operations}


def authenticate(page: Any, live_server: Any, user: User) -> None:
    # Whom the gate would stop has the app, or every address shows its set-up page.
    if mfa_enrolment_required(user):
        add_totp(user)
    client = WebClient()
    client.force_login(user)
    page.context.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": live_server.url,
            }
        ]
    )


def test_sign_out_in_the_menu_reaches_the_sign_in_page_on_a_slow_machine(page, live_server):
    # The menu's spare history entry is taken back late, and the server answers late.
    page.add_init_script("""const go = History.prototype.go;
      History.prototype.go = function (n) { setTimeout(() => go.call(this, n), 50); };""")
    ensure_roles()
    authenticate(page, live_server, make_admin("slow-sign-out"))
    page.goto(live_server.url + "/projects")

    def slow(**kwargs: Any) -> None:
        time.sleep(0.5)

    user_logged_out.connect(slow)
    try:
        sign_out(page)
    finally:
        user_logged_out.disconnect(slow)


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_environment_list_roles(page, live_server, ui_world, role):
    authenticate(page, live_server, ui_world["users"][role])
    scripts: set[str] = set()
    page.on(
        "request",
        lambda request: scripts.add(request.url) if request.resource_type == "script" else None,
    )
    page.goto(f"{live_server.url}/environments")
    expect(page.get_by_role("heading", name="Environments", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Acme ERP / Production", exact=True)).to_be_visible()
    sizes = {
        url.split("/static/")[-1]: len(
            gzip.compress(page.request.get(url).body(), compresslevel=6, mtime=0)
        )
        for url in scripts
    }
    assert sum(sizes.values()) <= FIRST_SCREEN_JS_MAX
    ARTIFACTS.mkdir(parents=True, exist_ok=True)  # a fresh CI checkout has no .tmp/
    (ARTIFACTS / f"javascript-{role}.json").write_text(
        json.dumps({"gzip_bytes": sum(sizes.values()), "scripts": sizes}, indent=2)
    )
    axe(page)
    for width in (1280, 640, 320):
        no_overflow(page, width)
        if width != 640:
            page.screenshot(
                path=str(ARTIFACTS / f"environments-{role}-{width}.png"), full_page=True
            )
    page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_role("button", name="Search options", exact=True).click()
    page.get_by_role("button", name="Staging", exact=True).click()
    page.keyboard.press("Escape")
    expect(page.get_by_text("1–25 of 28", exact=True)).to_be_visible()
    page.get_by_role("button", name="Next page", exact=True).click()
    expect(page.get_by_text("26–28 of 28", exact=True)).to_be_visible()
    assert "filter=staging" in page.url and "cursor=" in page.url
    if role != "administrator":
        assert "Beta" not in page.locator("main").inner_text()
    page.get_by_role("button", name="Previous page", exact=True).click()
    page.get_by_role("columnheader", name=re.compile("^Environment")).click()
    expect(page.get_by_role("link", name="Acme ERP / Staging 24", exact=True)).to_be_visible()
    # A keyboard resizer narrows one column while the last column keeps its width.
    resizer = page.get_by_role("slider", name=re.compile("^Resize Environment"))
    resizer.focus()
    last_width = page.locator("thead th").last.bounding_box()["width"]
    page.keyboard.press("ArrowLeft")
    assert page.locator("thead th").last.bounding_box()["width"] >= last_width - 1
    assert (
        page.locator("tbody td").first.evaluate(
            "e => getComputedStyle(e.firstElementChild).whiteSpace"
        )
        == "nowrap"
    )
    page.get_by_role("link", name="Acme ERP / Staging 24", exact=True).click()
    expect(page.get_by_role("heading", name="Staging 24", exact=True)).to_be_visible()
    # An environment opens in its project's workspace (0120) and keeps the list it came from.
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    expect(crumbs.get_by_role("link", name="Acme ERP", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Next record")).to_be_visible()
    axe(page)
    page.goto(f"{live_server.url}/environments/{ui_world['prod'].pk}")
    expect(page.get_by_role("heading", name="Production", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Next record")).to_have_count(0)
    expect(page.get_by_role("tab", name="Operations", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="0 Operations", exact=True)).to_have_count(0)
    for width in (1280, 640, 320):
        no_overflow(page, width)
        if width != 640:
            page.screenshot(path=str(ARTIFACTS / f"environment-{role}-{width}.png"), full_page=True)
    axe(page)
    page.get_by_role("tab", name="Operations", exact=True).click()
    expect(page.get_by_text("No operations yet.", exact=True)).to_be_visible()
    page.get_by_role("link", name="View all", exact=True).click()
    expect(page.get_by_role("heading", name="Operations", exact=True)).to_be_visible()
    expect(page.get_by_text("0–0 of 0", exact=True)).to_be_visible()
    assert f"environment={ui_world['prod'].pk}" in page.url


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_operation_list_and_status_roles(page, live_server, ui_world, role):
    from .test_u5b_e2e import settled  # deferred: u5b imports this module

    authenticate(page, live_server, ui_world["users"][role])
    page.goto(f"{live_server.url}/operations")
    expect(page.get_by_role("heading", name="Operations", exact=True)).to_be_visible()
    expect(page.get_by_text("1–3 of 3", exact=True)).to_be_visible()
    axe(page)
    for width in (1280, 320):
        no_overflow(page, width)
        page.screenshot(path=str(ARTIFACTS / f"operations-{role}-{width}.png"), full_page=True)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_role("button", name="Search options", exact=True).click()
    page.get_by_role("button", name="Waiting for approval", exact=True).click()
    page.keyboard.press("Escape")
    page.get_by_role("columnheader", name=re.compile("^Status")).click()
    settled(page)
    page.locator("tbody tr").first.get_by_role("link").first.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_contain_text("on Acme ERP / Staging 00")
    expect(page.get_by_text("1 / 3", exact=True)).to_be_visible()
    page.get_by_role("button", name="Next record", exact=True).click()
    expect(page.get_by_text("2 / 3", exact=True)).to_be_visible()
    button = page.get_by_role("button", name="Approve", exact=True)
    if role == "administrator":
        expect(button).to_have_attribute("aria-disabled", "false")
    else:
        expect(button).to_have_count(0)
    if role == "functional_consultant":
        token = json.loads(page.locator("#start-data").text_content())["csrf_token"]
        forged = page.request.post(
            f"{live_server.url}/api/v1/models/operations.operation/{ui_world['operations'][0].pk}/actions/approve",
            headers={"X-CSRFToken": token, "Content-Type": "application/json"},
            data=json.dumps({"plan_revision": 1}),
        )
        assert forged.status == 403
    page.get_by_role("tab", name="Approvals", exact=True).focus()
    page.keyboard.press("Home")
    expect(page.get_by_role("tablist").get_by_role("tab").first).to_be_focused()
    for width in (1280, 640, 320):
        no_overflow(page, width)
        axe(page)
        if width != 640:
            page.screenshot(path=str(ARTIFACTS / f"operation-{role}-{width}.png"), full_page=True)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Waiting for approval", exact=True
    ).click()
    expect(page.get_by_text("1–3 of 3", exact=True)).to_be_visible()
    assert "ordering=status" in page.url and "filter=waiting_for_approval" in page.url
