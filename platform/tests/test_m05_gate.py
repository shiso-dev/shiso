# ruff: noqa: E501  (the page scripts are one JavaScript line per statement)
"""The web app, end to end (`pytest -m web_gate`; runs in the CI test job).

The built web app against the live server, in Python Playwright, with committed data and the
three staff roles (administrator, developer, functional consultant). It reuses the browser
helpers of the earlier UI suites (`page`, `axe`, the settled-page wait, the viewport check, the
`ui_world` fixture and its scoped users) and adds what the exit needs: the four exit tasks per
role, the A01 sweep through UI URLs, A36 on pages, one keyboard-only journey, reflow at 320 px and
400% and at 1024 px and 200%, and the navigation checks. Every page the gate opens goes through
`look`, which runs axe on it.
"""

import json
import re
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import Client as WebClient
from django.utils import timezone
from playwright.sync_api import Page, expect

from base.accounts import services as account_services
from base.tenancy.models import Environment
from base.tests.invitations_grants_helpers import make_admin
from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.outbox_helpers import committed
from base.tests.setup_admin_helpers import GOOD_PASSWORD as PASSWORD
from base.view_engine.menu import declared_groups
from base.view_engine.registry import declarations
from discovery.models import Resource
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.operations import services
from fleet.tests.agents_helpers import make_agent, make_host
from mail.models import Notification
from monitoring.models import AlertRecipient, AlertRule, Channel, Delivery, MaintenanceWindow
from monitoring.tests.alerts_helpers import make_incident
from source.models import Branch, Commit, Repository

from .chatter_world import post
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import seed_alerting, settled, viewport_bounds
from .test_web_e2e import axe
from .test_web_e2e import page as page
from .ui_gates import ui_gate_failures

pytestmark = [pytest.mark.web_gate, pytest.mark.e2e, committed]
ROOT = Path(__file__).resolve().parents[2]
ROLES = ["administrator", "developer", "functional_consultant"]
SCOPED = ROLES[1:]


@pytest.fixture(autouse=True)
def browser_errors(page):
    """A script error or console error fails the test. Not-found pages are expected here, so the
    browser's own line for a 4xx answer is not an error; the API's answers are asserted instead.
    Nor is Chromium's word that it dropped the fade between two sign-in pages."""
    faded = re.compile(r"ViewTransition opt-in disabled|Transition was aborted because of invalid")
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "console",
        lambda message: (
            errors.append(message.text)
            if message.type == "error" and not re.search(r"status of 40[34]", message.text)
            else None
        ),
    )
    yield
    assert [e for e in errors if not faded.search(e)] == []


def look(page: Page, live_server: Any, path: str, *, refused: bool = False) -> None:
    """Open a page, wait until it has finished loading, and run axe on it. A page that must show
    the not-found page (`refused`) is checked as that page, not as a finished one."""
    page.goto(live_server.url + path)
    if refused:
        try:
            page.wait_for_function(
                "() => /Not found|Not allowed|Page not found|cannot find that/.test("
                "document.querySelector('main')?.innerText ?? '')",
                timeout=8000,
            )
        except Exception as error:
            raise AssertionError(
                f"{path} did not refuse: {page.locator('body').inner_text()}"
            ) from error
    else:
        settled(page)
    axe(page)


@pytest.fixture
def gate_world(ui_world):
    """`ui_world` plus observations of every freshness and another client's records of every kind
    (an environment, its project and client, an operation, a host and a resource)."""
    envs, now = ui_world["envs"], timezone.now()
    live = make_host("m05-live")
    make_agent(host=live)
    seed_resource(live, "fresh-service", envs[0])
    stale = seed_resource(live, "stale-service", envs[1])
    Resource.objects.filter(pk=stale.pk).update(last_seen=now - timedelta(hours=2))
    dead = make_host("m05-dead")
    make_agent(host=dead, last_seen=now - timedelta(minutes=30))
    seed_resource(dead, "offline-service", envs[2])
    beta = Environment.objects.get(name="Beta ERP / Production")
    beta_host = make_host("beta-host")
    make_agent(host=beta_host)
    resource = seed_resource(beta_host, "other-client-service", beta)
    operation = services.create_operation(
        ui_world["users"]["administrator"],
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "environment", "id": beta.pk}],
        arguments={"message": "Beta only"},
        idempotency_key="m05-beta-operation",
    )[0]
    incident = make_incident(environment=beta)
    seed_alerting(beta, incident)
    administrator = ui_world["users"]["administrator"]
    colleague = make_admin("beta-colleague")
    told = post(colleague, beta, "Beta only", mentions=[administrator.pk])
    assert told.status_code == 201, told.content
    repository = Repository.objects.create(
        project=beta.project, address="git@git.example.com:beta/addons.git"
    )
    hidden = {
        "accounts.ServiceAccount": account_services.create_service_account(
            administrator, colleague, "beta-export"
        ).pk,
        "tenancy.Client": beta.client_id,
        "tenancy.Project": beta.project_id,
        "tenancy.Environment": beta.pk,
        "operations.Operation": operation.pk,
        "agents.Host": beta_host.pk,
        "discovery.Resource": resource.pk,
        "discovery.Candidate": resource.pk,
        "monitoring.Incident": incident.pk,
        "monitoring.AlertRule": AlertRule.objects.earliest("pk").pk,
        "monitoring.Channel": Channel.objects.earliest("pk").pk,
        "monitoring.AlertRecipient": AlertRecipient.objects.get(environment=beta).pk,
        "monitoring.MaintenanceWindow": MaintenanceWindow.objects.get(environment=beta).pk,
        "monitoring.Delivery": Delivery.objects.filter(incident=incident).earliest("pk").pk,
        "source.Repository": repository.pk,
        "source.Branch": Branch.objects.create(repository=repository, name="main").pk,
        "source.Commit": Commit.objects.create(
            repository=repository, number="b" * 40, committed_at=now
        ).pk,
        "mail.Notification": Notification.objects.get(message=told.json()["id"]).pk,
    }
    return {**ui_world, "hidden": hidden}


# --- the four exit tasks -------------------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
def test_each_role_finds_an_instance_reads_its_environment_and_observation_and_operation_history(
    page, live_server, gate_world, role
):
    authenticate(page, live_server, gate_world["users"][role])
    look(page, live_server, "/attention")
    # 1. find an instance: the shared search, then the record
    page.keyboard.press("Control+k")
    search = page.get_by_role("combobox", name="Search projects, servers and everything else")
    search.fill("Staging 00")
    option = page.get_by_role("option", name=re.compile(r"Staging 00"))
    expect(option.first).to_be_visible()
    option.first.click()
    settled(page)
    axe(page)
    expect(page.get_by_role("heading", name="Staging 00", exact=True)).to_be_visible()
    # 2. understand its environment: project, kind and client are on the page
    main = page.locator("main")
    for text in ("Acme ERP", "Staging", "Acme Trading", "fresh-service"):
        expect(main.get_by_text(text).first).to_be_visible()
    # 3. inspect its last observation: the state in words and how old it is
    observed = main.locator("[data-tone]").filter(has_text="Up to date")
    expect(observed).to_have_count(1)
    assert re.search(r"Just now|min ago|ago", observed.inner_text()), observed.inner_text()
    # 4. locate operation history: the Operations tab, then the full list for this environment
    page.get_by_role("tab", name="Operations", exact=True).click()
    expect(page.get_by_text("on Acme ERP / Staging 00").first).to_be_visible()
    axe(page)
    page.get_by_role("link", name="View all", exact=True).click()
    settled(page)
    axe(page)
    expect(page.get_by_role("heading", name="Operations", exact=True)).to_be_visible()
    assert f"environment={gate_world['envs'][0].pk}" in page.url
    expect(page.get_by_text("1–3 of 3", exact=True)).to_be_visible()
    # a scoped role reads nothing of another client on any of these pages
    page.goto(f"{live_server.url}/environments")
    settled(page)
    if role != "administrator":
        assert "Beta" not in page.locator("main").inner_text()
    page.keyboard.press("Control+k")
    # wait for the search answer, not a fixed sleep: its time varies under load
    with page.expect_response(lambda r: "/api/v1/search?q=Beta" in r.url):
        page.get_by_role("combobox", name="Search projects, servers and everything else").fill(
            "Beta"
        )
    beta = page.get_by_role("option").filter(has_text="Beta")
    if role == "administrator":
        expect(beta.first).to_be_visible()  # the answer is rendered
    else:
        expect(page.get_by_text("Nothing matches this search.")).to_be_visible()
        assert beta.count() == 0


# --- A01 through UI URLs -------------------------------------------------------------------------

# Models whose records belong to no client, so there is no other client's record to guess.
NOT_CLIENT_OWNED = {"accounts.User", "accounts.Role", "modules.Module", "configuration.Setting"}
# Administrator-only, and an audit event or a secret belongs to no client
NOT_CLIENT_OWNED |= {"vault.Secret", "audit.AuditEvent"}
NOT_CLIENT_OWNED |= {"mail_server.MailServer"}  # administrator-only, one list for the whole system


def hidden_urls(world: dict[str, Any]) -> list[tuple[str, str, int]]:
    """(model, UI path, record id) for every way the app opens another client's record. The test
    fails when a declared model is neither mapped nor named as not owned by a client, so a new
    surface cannot escape the sweep."""
    urls = []
    for declaration in declarations().values():
        if declaration.model in NOT_CLIENT_OWNED:
            continue
        pk = world["hidden"].get(declaration.model)
        assert pk, f"{declaration.model}: add another client's record of this kind to gate_world"
        views = ["", "?view=form"] + (["?view=workspace"] if declaration.workspace else [])
        urls += [(declaration.model, f"{declaration.route}/{pk}{v}", pk) for v in views]
    return urls


@pytest.mark.parametrize("role", SCOPED)
def test_another_clients_records_by_url_show_not_found_and_are_never_read(
    page, live_server, gate_world, role
):
    authenticate(page, live_server, gate_world["users"][role])
    reads: list[tuple[int, str]] = []
    page.on(
        "response",
        lambda r: reads.append((r.status, urlsplit(r.url).path)) if "/api/" in r.url else None,
    )
    for _model, path, pk in hidden_urls(gate_world):
        reads.clear()
        look(page, live_server, path, refused=True)
        text = page.locator("main").inner_text()
        assert re.search(r"Not found|Not allowed|Page not found|cannot find that", text), (
            path,
            text,
        )
        assert "Beta" not in text and "beta" not in text.lower(), (path, text)
        got = [u for status, u in reads if status < 400 and re.search(rf"/{pk}(/|$)", u)]
        assert got == [], (path, got)
    # the same records through list filters show nothing either
    hidden = gate_world["hidden"]
    for path in (
        f"/environments?project={hidden['tenancy.Project']}",
        f"/operations?environment={hidden['tenancy.Environment']}",
    ):
        page.goto(live_server.url + path)
        page.wait_for_timeout(800)
        assert "Beta" not in page.locator("main").inner_text(), path


# --- A36 on pages --------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
def test_stale_offline_and_unknown_observations_are_worded_with_their_age_and_never_healthy(
    page, live_server, gate_world, role
):
    """The API and the wording are covered by test_read_observation and the colour and dot rules by
    ui_gates (every-surface walk); this puts all four states on real pages for each role."""
    authenticate(page, live_server, gate_world["users"][role])
    envs, prod = gate_world["envs"], gate_world["prod"]
    cases = [
        (envs[0], "Up to date", "success"),
        (envs[1], "Out of date", "warning"),
        (envs[2], "Offline", "danger"),
        (prod, "Not checked yet", "neutral"),
    ]
    for env, word, tone in cases:
        look(page, live_server, f"/environments/{env.pk}")
        said = page.locator("main [data-tone]").filter(has_text=word)
        # the line under the name says an old check too: it is counted apart from the chip
        chip = said.filter(has_not_text="Last check:")
        expect(chip).to_have_count(1)
        line = said.filter(has_text="Last check:")
        expect(line).to_have_count(1 if word in ("Out of date", "Offline") else 0)
        assert chip.get_attribute("data-tone") == tone, (env.name, word)
        if word == "Not checked yet":
            assert "ago" not in chip.inner_text() and "Just now" not in chip.inner_text()
        else:
            assert re.search(r"Just now|ago|\d{4}", chip.inner_text()), chip.inner_text()
        assert [x for x in ui_gate_failures(page, f"/environments/{env.pk}") if "A36" in x] == []
    healthy = page.locator("main [data-tone=success]")
    expect(healthy).to_have_count(0)  # the last page is the unknown one
    project = prod.project
    look(page, live_server, f"/projects/{project.pk}?view=workspace")
    assert [x for x in ui_gate_failures(page, "") if "A36" in x] == []
    dots = page.locator("[data-status]")
    assert {d.get_attribute("data-status") for d in dots.all()} - {"fresh"}, (
        "no unhealthy dot drawn"
    )


# --- what a role may do is the server's answer -----------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
def test_approve_is_offered_and_accepted_only_for_the_role_that_may_approve(
    page, live_server, gate_world, role
):
    """The action list the API gives each role, the button the page draws from it, and a request
    forged around the button."""
    authenticate(page, live_server, gate_world["users"][role])
    operation = gate_world["operations"][0]
    allowed = role == "administrator"
    shown = page.request.get(
        f"{live_server.url}/api/v1/models/operations.operation/{operation.pk}"
    ).json()
    assert shown["actions"]["approve"]["allowed"] is allowed
    look(page, live_server, f"/operations/{operation.pk}")
    button = page.get_by_role("button", name="Approve", exact=True)
    if allowed:
        expect(button).to_have_attribute("aria-disabled", "false")
    else:
        # the record is on the page, so the button is not just late
        expect(page.get_by_role("heading", name=shown["summary"].rstrip("."))).to_be_visible()
        expect(button).to_have_count(0)
        token = json.loads(page.locator("#start-data").text_content())["csrf_token"]
        forged = page.request.post(
            f"{live_server.url}/api/v1/models/operations.operation/{operation.pk}/actions/approve",
            headers={"X-CSRFToken": token, "Content-Type": "application/json"},
            data=json.dumps({"plan_revision": 1}),
        )
        assert forged.status == 403


# --- keyboard only -------------------------------------------------------------------------------

# kept in sessionStorage so a full page load (the sign-in) does not reset the count
NO_MOUSE = """for (const type of ['mousedown', 'pointerdown', 'mouseup'])
  addEventListener(type, () => sessionStorage.mouseEvents = +(sessionStorage.mouseEvents || 0) + 1, true);"""


def tab_to(page: Page, selector: str, limit: int = 60) -> None:
    """Tab until the focused element matches the selector."""
    for _ in range(limit):
        if page.evaluate("(s) => !!document.activeElement?.matches(s)", selector):
            return
        page.keyboard.press("Tab")
    raise AssertionError(f"Tab never reached {selector}")


def test_sign_in_open_a_list_open_a_record_and_go_back_with_no_mouse(page, live_server, gate_world):
    user = gate_world["users"]["functional_consultant"]
    user.set_password(PASSWORD)
    user.save()
    secret = add_totp(user)
    page.add_init_script(NO_MOUSE)
    page.goto(f"{live_server.url}/accounts/login/")
    axe(page)
    tab_to(page, "[name=login]")
    page.keyboard.type(user.username)
    page.keyboard.press("Tab")
    page.keyboard.type(PASSWORD)
    page.keyboard.press("Enter")
    with clock():
        expect(page.locator("[name=code]")).to_be_visible()
        tab_to(page, "[name=code]")
        page.keyboard.type(code_at(secret))
        page.keyboard.press("Enter")
        expect(page.get_by_role("heading", name="Attention", exact=True)).to_be_visible()
    settled(page)
    axe(page)
    # the list: the switcher and the app's tile are reached by Tab and opened with Enter
    tab_to(page, "header a[href='/home']")
    page.keyboard.press("Enter")
    expect(page.get_by_role("navigation", name="Apps")).to_be_visible()
    tab_to(page, "nav[aria-label='Apps'] a[href='/projects']")
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()
    settled(page)
    axe(page)
    # the record: the first row's link
    tab_to(page, "main a[href^='/projects/']")
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", name="Acme ERP", exact=True)).to_be_visible()
    settled(page)
    axe(page)
    # back: the breadcrumb to the list
    tab_to(page, "nav[aria-label=Breadcrumb] a[href='/projects']")
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()
    assert page.evaluate("sessionStorage.mouseEvents ?? 0") == 0


# --- reflow (WCAG 1.4.10 and 1.4.4) ---------------------------------------------------------------

# 400% of a 1280 x 1024 window is 320 x 256 CSS pixels; 200% of it is 640 x 512, and 200% of a
# 1024 wide window is 512.
FOUR_HUNDRED = (320, 256)
TWO_HUNDRED = [(1024, 768), (640, 512), (512, 384)]


def no_sideways_scroll(page: Page, width: int, height: int) -> None:
    page.set_viewport_size({"width": width, "height": height})
    page.wait_for_function("() => document.documentElement.scrollWidth <= window.innerWidth")
    viewport_bounds(page, width)


def test_sign_in_and_status_pages_reflow_at_320_px_and_400_percent_with_no_sideways_scroll(
    page, live_server, gate_world
):
    inviter = gate_world["users"]["administrator"]
    username = f"m05-{uuid.uuid4().hex[:8]}"
    _, raw = account_services.create_invitation(inviter, f"{username}@example.com", username)
    page.goto(f"{live_server.url}/accounts/login/")
    for size in ((320, 900), FOUR_HUNDRED):
        no_sideways_scroll(page, *size)
    axe(page)
    page.goto(f"{live_server.url}/invite/{raw}")
    expect(page.get_by_role("heading", name="Set your password")).to_be_visible()
    for size in ((320, 900), FOUR_HUNDRED):
        no_sideways_scroll(page, *size)
    axe(page)
    authenticate(page, live_server, gate_world["users"]["functional_consultant"])
    operation = gate_world["operations"][0]
    for path in ("/attention", f"/operations/{operation.pk}"):
        for size in ((320, 900), FOUR_HUNDRED):
            page.set_viewport_size({"width": 1280, "height": 900})
            look(page, live_server, path)
            no_sideways_scroll(page, *size)
            axe(page)


@pytest.mark.parametrize("role", ROLES)
def test_operations_journeys_stay_whole_at_1024_px_and_at_200_percent_zoom(
    page, live_server, gate_world, role
):
    authenticate(page, live_server, gate_world["users"][role])
    env, operation = gate_world["envs"][0], gate_world["operations"][0]
    journeys = [
        "/projects",
        f"/projects/{env.project_id}?view=workspace",
        "/environments",
        f"/environments/{env.pk}",
        "/operations",
        f"/operations/{operation.pk}",
    ]
    for width, height in TWO_HUNDRED:
        for path in journeys:
            page.set_viewport_size({"width": width, "height": height})
            look(page, live_server, path)
            viewport_bounds(page, width)
            axe(page)


# --- navigation ----------------------------------------------------------------------------------


def menu_items(page: Page, live_server: Any) -> dict[str, str]:
    """The role's side menu as the API gives it: label by route."""
    data = page.request.get(f"{live_server.url}/api/v1/navigation?version=2").json()
    return {item["label"]: item["route"] for app in data["apps"] for item in app["items"]}


@pytest.mark.parametrize("role", ROLES)
def test_every_menu_item_opens_and_no_page_the_role_may_open_is_missing_from_the_menu(
    page, live_server, gate_world, role
):
    authenticate(page, live_server, gate_world["users"][role])
    look(page, live_server, "/attention")
    shown = menu_items(page, live_server)
    # the home menu offers each app the answer names
    data = page.request.get(f"{live_server.url}/api/v1/navigation?version=2").json()
    look(page, live_server, "/home")
    expect(page.get_by_role("navigation", name="Apps").get_by_role("link")).to_have_text(
        [
            a["label"]
            for a in data["apps"]
            if a["key"] not in {"attention", "account", "mail.menu_inbox"}
        ]
    )
    # every item in the menu opens a page that does not refuse the role
    for route in shown.values():
        look(page, live_server, route)
    # every menu item the code declares: the page opens for the role exactly when it is listed
    for group in declared_groups():
        for item in group.items:
            page.goto(live_server.url + item.route)
            # a page the server itself refuses is a plain 404 with no app around it
            page.wait_for_function(
                "() => /\\w/.test(document.body.innerText) &&"
                " !/Loading|Opening/.test(document.body.innerText) &&"
                " !document.querySelector('[aria-busy=true]')"
            )
            text = page.locator("body").inner_text()
            opens = not re.search(
                r"[Nn]ot [Ff]ound|Not allowed|cannot find that|Could not load", text
            )
            assert opens == (item.label in shown), (role, item.label, text[:200])


@pytest.mark.parametrize("role", ROLES)
def test_the_record_pager_follows_the_filtered_list_and_a_breadcrumb_returns_to_its_state(
    page, live_server, gate_world, role
):
    authenticate(page, live_server, gate_world["users"][role])
    look(page, live_server, "/operations")
    page.get_by_role("button", name="Search options", exact=True).click()
    page.get_by_role("button", name="Waiting for approval", exact=True).click()
    page.keyboard.press("Escape")
    page.get_by_role("columnheader", name=re.compile("^Status")).click()
    settled(page)
    total = 4 if role == "administrator" else 3  # the administrator also sees the other client's
    expect(page.get_by_text(f"1–{total} of {total}", exact=True)).to_be_visible()
    listed = page.url
    order = [
        a.get_attribute("href")
        for a in page.locator("tbody tr").locator("a[href^='/operations/']").all()
    ]
    order = list(dict.fromkeys(order))
    assert len(order) == total
    page.locator(f"tbody a[href='{order[0]}']").first.click()
    settled(page)
    seen = [urlsplit(page.url).path]
    for step in range(2, total + 1):
        page.get_by_role("button", name="Next record", exact=True).click()
        expect(page.get_by_text(f"{step} / {total}", exact=True)).to_be_visible()
        settled(page)
        seen.append(urlsplit(page.url).path)
    assert seen == order
    page.get_by_role("button", name="Previous record", exact=True).click()
    expect(page.get_by_text(f"{total - 1} / {total}", exact=True)).to_be_visible()
    axe(page)
    page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Waiting for approval", exact=True
    ).click()
    expect(page.get_by_text(f"1–{total} of {total}", exact=True)).to_be_visible()
    before, after = (parse_qs(urlsplit(u).query) for u in (listed, page.url))
    assert before == after, (listed, page.url)


# --- E16 measurements ------------------------------------------------------------------------------

MEASURED = ROOT / ".tmp/u7e/e16.json"
# From the click on the first operation row to its detail page showing, inside the page.
LIST_TO_DETAIL_JS = """() => {
  const row = document.querySelector('tbody a[href^="/operations/"]');
  const path = new URL(row.href).pathname;
  let t0 = 0, first = 0;
  const watch = () => {
    const main = document.querySelector('main');
    if (!first && location.pathname === path) first = performance.now() - t0;
    if (location.pathname === path && main.querySelector('h1') &&
        !main.querySelector('[aria-busy=true]') && !/Loading|Opening/.test(main.textContent))
      return window.__result = { url_changed_ms: Math.round(first), shown_ms: Math.round(performance.now() - t0) };
    requestAnimationFrame(watch);
  };
  row.addEventListener('click', () => { t0 = performance.now(); requestAnimationFrame(watch); }, { once: true });
}"""


def test_first_screen_javascript_load_times_and_cache_headers_are_measured(
    page, live_server, gate_world
):
    """Recorded in docs/evidence/M05.md; only the existing size limit is asserted."""
    import gzip

    from .test_u5b_e2e import declared_routes
    from .ui_gates import FIRST_SCREEN_JS_MAX

    authenticate(page, live_server, gate_world["users"]["administrator"])
    routes = declared_routes(page, live_server)
    scripts: set[str] = set()
    page.on(
        "request",
        lambda request: scripts.add(request.url) if request.resource_type == "script" else None,
    )
    sizes: dict[str, int] = {}
    for name, route in routes:
        scripts.clear()
        page.goto(live_server.url + route)
        settled(page)
        sizes[name] = sum(
            len(gzip.compress(page.request.get(url).body(), compresslevel=6, mtime=0))
            for url in scripts
        )
    assert max(sizes.values()) < FIRST_SCREEN_JS_MAX, max(sizes.items(), key=lambda kv: kv[1])
    # shell load: a new browser context starts with an empty cache (cold); the second load in the
    # same context finds the hashed assets cached (warm). "Shell visible" is the logo drawn.
    shell: dict[str, int] = {}
    context = page.context.browser.new_context(storage_state=page.context.storage_state())
    shell_page = context.new_page()
    for label in ("cold", "warm"):
        shell_page.goto(live_server.url + "/attention", wait_until="commit")
        shell_page.wait_for_selector("a[aria-label='SHISO: All apps']")
        shell[label] = shell_page.evaluate("() => Math.round(performance.now())")
    context.close()
    # list to detail: the first open fetches the record; going back and opening it again finds
    # it cached. `url_changed_ms` is when the detail page replaced the list on screen.
    page.goto(live_server.url + "/operations")
    settled(page)
    times = []
    for _ in range(3):
        page.evaluate("window.__result = null")
        page.evaluate(f"({LIST_TO_DETAIL_JS})()")
        page.locator("tbody a[href^='/operations/']").first.click()
        page.wait_for_function("() => window.__result")
        times.append(page.evaluate("window.__result"))
        page.go_back()
        page.locator("tbody a[href^='/operations/']").first.wait_for()
    # The live server serves /static/ through Django's test handler, which skips the middleware
    # that sets the cache headers, so the headers are read through the full stack.
    web = WebClient()
    web.force_login(gate_world["users"]["administrator"])
    index = web.get("/")
    asset_url = next((u for u in scripts if "/static/" in u), "")
    asset = web.get("/static/" + asset_url.split("/static/")[-1])
    asset.close()  # a streamed file is only counted as finished once it is closed
    MEASURED.parent.mkdir(parents=True, exist_ok=True)
    MEASURED.write_text(
        json.dumps(
            {
                "first_screen_js_gzip_largest": max(sizes.items(), key=lambda kv: kv[1]),
                "first_screen_js_gzip_by_surface": sizes,
                "shell_visible_ms": shell,
                "list_to_detail_ms_first_then_cached": times,
                "index_html_cache_control": index.get("Cache-Control"),
                "hashed_asset": asset_url.split("/static/")[-1],
                "hashed_asset_cache_control": asset.get("Cache-Control"),
            },
            indent=2,
        )
    )
