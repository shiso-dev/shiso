"""In the built browser app: Restart, Start and Stop on an environment and on an Odoo service,
asking for them, and "Stopped on purpose". The agent's answers are made by the test."""

# ruff: noqa: F811
import re
from typing import Any

import pytest
from allauth.core.context import request_context
from django.test import RequestFactory
from playwright.sync_api import Locator, Page, expect

from base.tests.invitations_grants_helpers import make_admin
from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.outbox_helpers import committed
from discovery.models import DriftProposal, Relation, Resource
from discovery.models.resource import UNCONFIRMED
from fleet.agents import steps
from fleet.agents.models import Host
from fleet.operations import services
from fleet.operations.approvals import approve_operation
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent
from monitoring import probes
from workflows import activities
from workflows.tests.service_control_helpers import host, make_runtime, report
from workflows.tests.service_control_helpers import one_connection as one_connection

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import axe
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed, pytest.mark.usefixtures("one_connection")]
S = Operation.State
WIDTHS = [1440, 375]
UP = {"active_state": "active", "main_pid": 5}
DOWN = {"active_state": "inactive", "main_pid": 0}


class Odoo:
    """Services of one environment of `ui_world`, each running, on a server that answers."""

    def __init__(self, world: Any, key: str = "stg", *units: str, server: str = "") -> None:
        self.env = world["prod"] if key == "prod" else world["envs"][0]
        self.url = f"/environments/{self.env.pk}"
        self.host = host()
        if server:
            Host.objects.filter(pk=self.host.pk).update(name=server)
        make_agent(host=self.host)
        self.services = [self.add(unit) for unit in units or (f"odoo-{key}.service",)]

    def add(self, unit: str) -> Resource:
        runtime = make_runtime(self.host, unit, [self.env])
        Resource.objects.filter(pk=runtime.pk).update(status=UP)
        return runtime


def operation() -> Operation:
    """The newest service operation."""
    found = Operation.objects.filter(action_type__startswith="core.service.")
    return found.order_by("-created_at")[0]


def agent_answers(op: Operation) -> None:
    """The worker starts the operation and the agent does each step."""
    op.refresh_from_db()
    approval = op.approvals.filter(invalidated_at=None).first()
    if approval is not None:
        assert activities.begin_execution(str(op.pk), approval.pk, 1) == ""
    else:
        services.transition(op, S.RUNNING)
    found = activities.run_action(str(op.pk)) or {}
    outcome = "succeeded"
    for step in found.get("steps", [found]):
        report(steps.ensure_task(op, **step))
        outcome = activities.run_agent_task(str(op.pk), **step)["outcome"]
    activities.finish(str(op.pk), outcome, "")


def view(page: Page, live_server: Any, user: Any, path: str, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 812 if width == 375 else 900})
    authenticate(page, live_server, user)
    page.goto(f"{live_server.url}{path}")
    settled(page)


def gear(page: Page) -> Locator:
    return page.get_by_role("button", name="Record actions")


def offered(page: Page, name: str, width: int) -> Locator:
    """The header's button, or on the phone the gear's item (which this opens). Stop is always
    in the gear."""
    if width == 375 or name.endswith("..."):
        gear(page).click()
        return page.get_by_role("menuitem", name=name, exact=True)
    return page.locator("main").get_by_role("button", name=name, exact=True)


def without_logs(page: Page) -> None:
    """The log relay waits for an agent, which no test runs: its request stays in the browser."""
    page.route("**/api/v1/monitoring/logs/**", lambda route: None)


def window(page: Page, name: str, title: str, width: int) -> Locator:
    offered(page, name, width).click()
    dialog = page.get_by_role("dialog", name=title, exact=True)
    expect(dialog).to_be_visible()
    return dialog


def confirm(dialog: Locator, name: str) -> None:
    dialog.get_by_role("button", name=name, exact=True).click()


def code_field(dialog: Locator) -> Locator:
    return dialog.get_by_role("textbox", name="Two-step code")


def told(page: Page, words: str) -> Locator:
    """The message: the live region says it once more for who does not see it."""
    return page.get_by_role("list", name="Notifications").get_by_text(words)


def places(page: Page, width: int) -> list[Any]:
    """Where the gear, Restart where it is a button, the tabs and the first group of fields stand.
    A developer has no Edit."""
    main = page.locator("main")
    found = [gear(page), main.get_by_role("tablist").first, main.locator("dl").first]
    if width != 375:
        found.append(main.get_by_role("button", name="Restart", exact=True))
    boxes = [each.bounding_box() for each in found]
    assert all(boxes)
    return boxes


def status_line(page: Page, words: str) -> Locator:
    return page.locator("main").get_by_text(re.compile(words)).first


@pytest.mark.parametrize(("width", "keyboard"), [(1440, False), (375, False), (1440, True)])
def test_a_developer_restarts_staging_and_stays_on_the_page(
    page, live_server, ui_world, width, keyboard
):
    odoo = Odoo(ui_world)
    view(page, live_server, ui_world["users"]["developer"], odoo.url, width)
    before, address = places(page, width), page.url
    if keyboard:
        button = page.locator("main").get_by_role("button", name="Restart", exact=True)
        button.press("Enter")
        dialog = page.get_by_role("dialog", name="Restart Odoo")
        expect(dialog.get_by_role("button", name="Restart")).to_be_focused()
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(button).to_be_focused()
        page.keyboard.press("Enter")
        expect(dialog.get_by_role("button", name="Restart")).to_be_focused()
        page.keyboard.press("Enter")
    else:
        dialog = window(page, "Restart", "Restart Odoo", width)
        expect(dialog.get_by_role("textbox")).to_have_count(0)
        axe(page)
        confirm(dialog, "Restart")
    expect(dialog).to_have_count(0)
    expect(told(page, "Restart queued.")).to_be_visible()
    assert page.url == address
    line = status_line(page, "^(Restart queued|Restarting since .*)$")
    expect(line).to_be_visible()
    button = offered(page, "Restart", width)
    expect(button).to_have_attribute("aria-disabled", "true")
    if width == 375:
        page.keyboard.press("Escape")
    else:
        button.hover()
        expect(page.get_by_role("tooltip").filter(has_text="A restart is")).to_be_visible()
    assert places(page, width) == before
    agent_answers(operation())
    expect(line).to_have_count(0)  # without a reload
    expect(offered(page, "Restart", width)).not_to_have_attribute("aria-disabled", "true")
    if width == 375:
        page.keyboard.press("Escape")
    assert places(page, width) == before
    assert operation().state == "succeeded"


@pytest.mark.parametrize("width", WIDTHS)
def test_on_production_one_asks_and_an_administrator_approves(page, live_server, ui_world, width):
    odoo = Odoo(ui_world, "prod")
    admin = make_admin("approver")
    view(page, live_server, ui_world["users"]["developer"], odoo.url, width)
    dialog = window(page, "Request restart", "Request restart", width)
    expect(dialog.get_by_title("Production")).to_be_visible()
    dialog.get_by_role("textbox", name="Reason").fill("The client is on the phone.")
    confirm(dialog, "Request restart")
    expect(status_line(page, "^Restart waits for approval$")).to_be_visible()
    op = operation()
    assert (op.is_request, op.reason) == (True, "The client is on the phone.")
    view(page, live_server, admin, f"/operations/{op.pk}", width)
    expect(page.get_by_text("The client is on the phone.")).to_be_visible()
    offered_approve = page.get_by_role("button", name="Approve", exact=True)
    offered_approve.click()
    approval = page.get_by_role("dialog", name="Approve operation")
    expect(approval.get_by_text("The client is on the phone.")).to_be_visible()
    with clock(1):
        code_field(approval).fill(code_at(add_totp(admin), 1))
        confirm(approval, "Approve")
        expect(approval).to_have_count(0)
    assert op.approvals.count() == 1


def test_a_consultant_asks_on_staging_by_touch_and_a_developer_approves(
    page, live_server, ui_world
):
    odoo = Odoo(ui_world)
    phone = page.context.browser.new_context(
        has_touch=True, is_mobile=True, viewport={"width": 375, "height": 812}
    ).new_page()
    authenticate(phone, live_server, ui_world["users"]["functional_consultant"])
    phone.goto(f"{live_server.url}{odoo.url}")
    settled(phone)
    gear(phone).tap()
    expect(phone.get_by_role("menuitem", name="Restart", exact=True)).to_have_count(0)
    phone.get_by_role("menuitem", name="Request restart", exact=True).tap()
    dialog = phone.get_by_role("dialog", name="Request restart")
    expect(dialog.get_by_text(re.compile("^Waits for "))).to_be_visible()
    reason = dialog.get_by_role("textbox", name="Reason")
    expect(reason).to_be_focused()
    reason.fill("Staging hangs.")
    dialog.get_by_role("button", name="Request restart").tap()
    expect(status_line(phone, "^Restart waits for approval$")).to_be_visible()
    developer = ui_world["users"]["developer"]
    view(page, live_server, developer, f"/operations/{operation().pk}", 1440)
    page.get_by_role("button", name="Approve", exact=True).click()
    approval = page.get_by_role("dialog", name="Approve operation")
    expect(approval.get_by_text("Staging hangs.")).to_be_visible()
    with clock(1):
        if code_field(approval).count():
            code_field(approval).fill(code_at(add_totp(developer), 1))
        confirm(approval, "Approve")
        expect(approval).to_have_count(0)
    agent_answers(operation())
    assert operation().state == "succeeded"


@pytest.mark.parametrize("width", WIDTHS)
def test_an_administrator_restarts_production_with_the_code_after_a_wrong_one(
    page, live_server, ui_world, width
):
    odoo = Odoo(ui_world, "prod")
    admin = ui_world["users"]["administrator"]
    view(page, live_server, admin, odoo.url, width)
    dialog = window(page, "Restart", "Restart Odoo", width)
    expect(code_field(dialog)).to_be_focused()
    before = Operation.objects.filter(action_type="core.service.restart").count()
    with clock(1):
        code_field(dialog).fill("000000" if code_at(add_totp(admin), 1) != "000000" else "111111")
        confirm(dialog, "Restart")
        expect(dialog.get_by_text(re.compile("code", re.I)).last).to_be_visible()
        expect(code_field(dialog)).to_have_attribute("aria-invalid", "true")
        code_field(dialog).fill(code_at(add_totp(admin), 1))
        confirm(dialog, "Restart")
        expect(dialog).to_have_count(0)
    expect(told(page, "Restart queued.")).to_be_visible()
    assert Operation.objects.filter(action_type="core.service.restart").count() == before + 1
    assert operation().approvals.count() == 1


@pytest.mark.parametrize("width", WIDTHS)
def test_stopped_on_purpose_and_started_again(page, live_server, ui_world, width):
    odoo = Odoo(ui_world)
    developer = ui_world["users"]["developer"]
    developer.first_name, developer.last_name = "Ana", "Costa"
    developer.save(update_fields=["first_name", "last_name"])
    view(page, live_server, developer, odoo.url, width)
    dialog = window(page, "Stop...", "Stop Odoo", width)
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    expect(dialog.get_by_text(re.compile("It may start again"))).to_be_visible()
    confirm(dialog, "Stop")
    expect(dialog).to_have_count(0)
    agent_answers(operation())
    stop = operation()
    main = page.locator("main")
    expect(main.get_by_text("Stopped on purpose", exact=True).first).to_be_visible()
    line = main.get_by_text(re.compile(r"Stopped on purpose by Ana Costa, \d"))
    expect(line).to_be_visible()
    expect(line.locator("a")).to_have_attribute("href", f"/operations/{stop.pk}")
    dialog = window(page, "Start", "Start Odoo", width)
    confirm(dialog, "Start")
    expect(dialog).to_have_count(0)
    agent_answers(operation())
    expect(main.get_by_text(re.compile("Stopped on purpose"))).to_have_count(0)
    expect(offered(page, "Restart", width)).to_be_visible()


def test_without_access_to_the_operation_the_stop_names_nobody(page, live_server, ui_world):
    odoo = Odoo(ui_world)
    admin = ui_world["users"]["administrator"]
    stop = services.create_operation(  # from the server, which a consultant does not see
        admin,
        action_type="core.service.stop",
        action_version=1,
        targets=[{"type": "host", "id": odoo.host.pk}],
        arguments={"unit": odoo.services[0].name},
        idempotency_key="stop-from-the-server",
    )[0]
    with clock(1), request_context(RequestFactory().post("/")):
        approve_operation(admin, stop, 1, code_at(add_totp(admin), 1))
    agent_answers(stop)
    consultant = ui_world["users"]["functional_consultant"]
    view(page, live_server, consultant, odoo.url, 1440)
    assert (
        page.request.get(f"{live_server.url}/api/v1/models/operations.operation/{stop.pk}").status
        == 404
    )
    line = page.locator("main").get_by_text(re.compile(r"^Stopped on purpose, \d"))
    expect(line).to_be_visible()
    expect(line.locator("a")).to_have_count(0)


@pytest.mark.parametrize("width", WIDTHS)
def test_where_the_buttons_stand_and_that_editing_takes_them_away(
    page, live_server, ui_world, width
):
    odoo = Odoo(ui_world)
    admin = ui_world["users"]["administrator"]
    view(page, live_server, admin, odoo.url, width)
    main = page.locator("main")
    edit = main.get_by_role("button", name="Edit", exact=True)
    header = main.get_by_role("button", name="Restart", exact=True)
    if width == 375:
        expect(header).to_have_count(0)  # in the gear only
        expect(edit).to_be_visible()
        expect(gear(page)).to_be_visible()
    else:
        assert edit.bounding_box()["x"] < header.bounding_box()["x"]
        setup = main.get_by_role("button", name="Set up on server")
        assert header.bounding_box()["x"] < setup.bounding_box()["x"]
        gear(page).click()
        expect(page.get_by_role("menuitem", name="Stop...")).to_be_visible()
        expect(page.get_by_role("menuitem", name="Restart", exact=True)).to_have_count(0)
        page.keyboard.press("Escape")
    expect(offered(page, "Restart", width)).to_be_visible()
    if width == 375:
        page.keyboard.press("Escape")
    else:
        page.keyboard.press("Control+k")
        expect(page.get_by_role("option", name=re.compile("^Restart"))).to_be_visible()
        page.keyboard.press("Escape")
        page.keyboard.press("r")  # no letter key of its own
        expect(page.get_by_role("dialog")).to_have_count(0)
    edit.click()
    expect(main.get_by_role("button", name="Save changes", exact=True)).to_be_visible()
    expect(header).to_have_count(0)
    if gear(page).count():
        gear(page).click()
        expect(page.get_by_role("menuitem", name=re.compile("Restart|Stop"))).to_have_count(0)
        page.keyboard.press("Escape")
    main.get_by_role("button", name="Discard").click()
    expect(offered(page, "Restart", width)).to_be_visible()


def test_two_services_are_named_each_with_its_server(page, live_server, ui_world):
    odoo = Odoo(ui_world, "stg", "odoo-web.service", "odoo-jobs.service", server="web-server-1")
    view(page, live_server, ui_world["users"]["administrator"], odoo.url, 1440)
    dialog = window(page, "Restart", "Restart Odoo", 1440)
    for words in ("odoo-web.service", "odoo-jobs.service", "web-server-1"):
        expect(dialog.get_by_text(words).first).to_be_visible()
    confirm(dialog, "Restart")
    expect(dialog).to_have_count(0)
    agent_answers(operation())
    assert operation().state == "succeeded"


def test_health_of_two_servers_has_a_heading_for_each(page, live_server, ui_world):
    odoo = Odoo(ui_world, server="web-server-1")
    second = host()
    Host.objects.filter(pk=second.pk).update(name="web-server-2")
    agent, _ = make_agent(host=second)
    make_runtime(second, "odoo-second.service", [odoo.env])
    probes.probe_list(agent)  # Health is on the page once a probe reports
    health = f"{odoo.url}#tab=health_tab"
    view(page, live_server, ui_world["users"]["administrator"], health, 1440)
    for name in ("web-server-1", "web-server-2"):
        heading = page.locator("main").get_by_role("heading", name=re.compile(name))
        expect(heading).to_be_visible()
    # each server's one service stands under that server
    text = page.locator("main").inner_text()
    at = {w: text.index(w) for w in ("web-server-1", "web-server-2")}
    for name, unit in (("web-server-1", "odoo-stg"), ("web-server-2", "odoo-second")):
        start = at[name]
        end = min([v for v in at.values() if v > start], default=len(text))
        assert unit in text[start:end], f"{unit} under {name}"
    view(page, live_server, ui_world["users"]["functional_consultant"], health, 1440)
    expect(page.locator("main").get_by_role("heading", name="Its server")).to_have_count(2)


@pytest.mark.parametrize("width", WIDTHS)
def test_one_service_is_restarted_from_its_own_page(page, live_server, ui_world, width):
    odoo = Odoo(ui_world)
    path = f"/resources/{odoo.services[0].pk}"
    admin = ui_world["users"]["administrator"]
    without_logs(page)
    view(page, live_server, admin, path, width)
    dialog = window(page, "Restart", "Restart Odoo", width)
    with clock(1):  # a server target counts as production, so its code is asked
        code_field(dialog).fill(code_at(add_totp(admin), 1))
        confirm(dialog, "Restart")
        expect(dialog).to_have_count(0)
    agent_answers(operation())
    assert operation().targets[0]["type"] == "host"
    assert operation().state == "succeeded"


def test_a_moved_service_is_accepted_and_a_replaced_one_assigned_again(page, live_server, ui_world):
    odoo = Odoo(ui_world)
    service = odoo.services[0]
    service.attributes = {**service.attributes, "config_path": "/etc/odoo/old.conf"}
    service.status = {**UP, "moved": {"config_path": "/etc/odoo/new.conf"}}
    service.save(update_fields=["attributes", "status"])
    change = {"from": "/etc/odoo/old.conf", "to": "/etc/odoo/new.conf"}
    DriftProposal.objects.create(
        resource=service, scan=service.last_scan, changes={"config_path": change}
    )
    admin = ui_world["users"]["administrator"]
    without_logs(page)
    view(page, live_server, admin, f"/resources/{service.pk}", 1440)
    page.locator("main").get_by_role("button", name="Accept this change").click()
    dialog = page.get_by_role("dialog")
    for words in ("/etc/odoo/old.conf", "/etc/odoo/new.conf"):
        expect(dialog).to_contain_text(words)
    expect(dialog).to_contain_text("You confirm that this is still the same Odoo service.")
    dialog.get_by_role("button", name="Accept this change").click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("button", name="Accept this change")).to_have_count(0)

    serves = Relation.objects.filter(source=service, kind="serves")
    serves.update(basis=UNCONFIRMED)
    database = serves.get().target
    page.goto(f"{live_server.url}/resources/{service.pk}")
    settled(page)
    # the reason, with the way to where it is repaired
    link = page.locator("main").get_by_role("link", name=database.name).first
    expect(page.locator("main")).to_contain_text("assign the database")
    link.click()
    settled(page)
    page.locator("main").get_by_role("button", name="Assign again").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text(odoo.env.name)
    dialog.get_by_role("button", name="Assign again").click()
    expect(dialog).to_have_count(0)
    assert Resource.objects.get(pk=service.pk).judged()[1] == ""
