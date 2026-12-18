"""U6b2 in the built browser app: reject, revise, cancel, close as failed, retry and reconcile.
Every journey runs at 1280 and 375 and checks the API after each step; the captures land in
.tmp/u6b2 and the page gates (grid, repeated header words) run on the new states and dialogs."""

import json
from pathlib import Path
from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from playwright.sync_api import Page, expect

from base.accounts.models import Role
from base.tests.invitations_grants_helpers import make_admin
from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.outbox_helpers import committed
from base.tests.u6b1_retry_helpers import UNKNOWN
from fleet.operations import services
from fleet.operations.models import Operation, OutboxEvent
from fleet.tests.u6b1_retry_helpers import agent_operation, blocked, stuck, with_task

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, ui_gates
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
OUT = Path(__file__).resolve().parents[2] / ".tmp/u6b2"
WIDTHS = [1280, 375]
REASON = "Wrong environment for this change."


@pytest.fixture(params=WIDTHS, ids=lambda w: f"w{w}")
def width(request, page):
    page.set_viewport_size({"width": request.param, "height": 900})
    return request.param


def sign_in(page: Page, live_server, user) -> None:
    page.context.clear_cookies()
    authenticate(page, live_server, user)


def request_as(user, env, key: str, message: str = "First try") -> Operation:
    return services.create_operation(
        user,
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "environment", "id": env.pk}],
        arguments={"message": message},
        idempotency_key=key,
    )[0]


def open_operation(page: Page, live_server, op: Operation) -> None:
    page.goto(f"{live_server.url}/operations/{op.pk}")
    settled(page)


def detail(page: Page, live_server, op: Operation) -> dict[str, Any]:
    response = page.request.get(f"{live_server.url}/api/v1/models/operations.operation/{op.pk}")
    assert response.ok, response.status
    body: dict[str, Any] = response.json()
    return body


def shot(page: Page, name: str, width: int) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    page.wait_for_timeout(400)
    page.screenshot(path=str(OUT / f"{name}-{width}.png"))


def gates(page: Page, name: str, route: str, width: int) -> None:
    failures: list[str] = []
    ui_gates(page, name, route, width, failures)
    assert failures == [], "\n".join(failures)


def dialog_of(page: Page, title: str):
    dialog = page.get_by_role("dialog", name=title)
    dialog.wait_for()
    return dialog


def test_reject_revise_and_a_second_approver_approves(page, live_server, ui_world, width):
    admin, dev = ui_world["users"]["administrator"], ui_world["users"]["developer"]
    second = make_admin("u6b2-second")
    Authenticator.objects.filter(user=second).delete()
    secret = add_totp(second)  # production approval asks for a real code (decision 0147)
    op = request_as(dev, ui_world["prod"], "u6b2-journey-1", "First try")
    sign_in(page, live_server, admin)
    open_operation(page, live_server, op)
    page.get_by_role("button", name="Reject", exact=True).click()
    reject = dialog_of(page, "Reject operation")
    expect(reject.get_by_text("Production", exact=True)).to_be_visible()  # the target comes first
    shot(page, "reject-dialog-production", width)
    gates(page, "reject dialog", f"/operations/{op.pk}", width)
    reject.get_by_role("button", name="Reject", exact=True).click()
    expect(reject.get_by_text("Write the reason.")).to_be_visible()
    assert detail(page, live_server, op)["state"] == "waiting_for_approval"
    reject.get_by_role("textbox", name="Reason").fill(REASON)
    reject.get_by_role("button", name="Reject", exact=True).click()
    expect(reject).to_have_count(0)
    expect(page.get_by_text(REASON)).to_be_visible()
    body = detail(page, live_server, op)
    assert (body["state"], body["status"], body["rejection_reason"]) == (
        "rejected",
        "Rejected",
        REASON,
    )
    # status rules a button out: it is absent; a role refusal keeps it, disabled, with its reason
    for gone in ("Approve", "Reject", "Retry", "Close as failed"):
        expect(page.get_by_role("button", name=gone, exact=True)).to_have_count(0)
    revise_button = page.get_by_role("button", name="Revise", exact=True)
    expect(revise_button).to_have_attribute("aria-disabled", "true")
    revise_button.hover()
    expect(page.get_by_role("tooltip")).to_contain_text(
        "Only the person who requested this operation"
    )
    # one message per action
    expect(page.get_by_text("Operation rejected.")).to_have_count(1)
    page.wait_for_timeout(1500)
    expect(page.get_by_text("is now Rejected")).to_have_count(0)
    shot(page, "rejected-operation", width)
    gates(page, "rejected operation", f"/operations/{op.pk}", width)

    # the requester sees it in Attention with the reason, and revises
    sign_in(page, live_server, dev)
    page.goto(f"{live_server.url}/attention")
    settled(page)
    expect(page.get_by_text(REASON)).to_be_visible()
    shot(page, "attention-rejected", width)
    gates(page, "attention", "/attention", width)
    open_operation(page, live_server, op)
    page.get_by_role("button", name="Revise", exact=True).click()
    revise = dialog_of(page, "Revise operation")
    revise.get_by_role("button", name="Send for approval").click()  # unchanged: refused in words
    expect(page.get_by_text("Change the plan before sending it again")).to_be_visible()
    page.get_by_role("dialog").filter(has_text="Change the plan").get_by_role(
        "button"
    ).first.click()
    revise.get_by_role("textbox", name="Arguments").fill(json.dumps({"message": "Second try"}))
    revise.get_by_role("button", name="Send for approval").click()
    expect(revise).to_have_count(0)
    assert detail(page, live_server, op)["state"] == "waiting_for_approval"

    # a second approver, with MFA, approves the new revision
    sign_in(page, live_server, second)
    open_operation(page, live_server, op)
    page.get_by_role("button", name="Approve", exact=True).click()
    approve = dialog_of(page, "Approve operation")
    gates(page, "approve dialog", f"/operations/{op.pk}", width)
    with clock():
        approve.get_by_role("textbox", name="Two-step code").fill(code_at(secret))
        approve.get_by_role("button", name="Approve", exact=True).click()
        expect(approve).to_have_count(0)
    assert detail(page, live_server, op)["state"] in ("queued", "running")
    assert OutboxEvent.objects.filter(operation=op, kind="approval_signal").exists()


def test_reject_then_cancel(page, live_server, ui_world, width):
    admin, dev = ui_world["users"]["administrator"], ui_world["users"]["developer"]
    op = request_as(dev, ui_world["envs"][0], "u6b2-journey-2")
    sign_in(page, live_server, admin)
    open_operation(page, live_server, op)
    page.get_by_role("button", name="Reject", exact=True).click()
    reject = dialog_of(page, "Reject operation")
    reject.get_by_role("textbox", name="Reason").fill(REASON)
    reject.get_by_role("button", name="Reject", exact=True).click()
    expect(reject).to_have_count(0)
    sign_in(page, live_server, dev)
    open_operation(page, live_server, op)
    page.get_by_role("button", name="Cancel operation", exact=True).click()
    cancel = dialog_of(page, "Cancel operation")
    cancel.get_by_role("button", name="Cancel operation", exact=True).click()
    expect(cancel.get_by_text("Write the reason.")).to_be_visible()
    cancel.get_by_role("textbox", name="Reason").fill("No longer needed")
    cancel.get_by_role("button", name="Cancel operation", exact=True).click()
    expect(cancel).to_have_count(0)
    body = detail(page, live_server, op)
    assert (body["state"], body["status"]) == ("canceled", "Cancelled")
    assert OutboxEvent.objects.filter(operation=op, kind="cancel_signal").exists()


def test_needs_attention_closes_as_failed_and_never_as_succeeded(
    page, live_server, ui_world, width
):
    admin = ui_world["users"]["administrator"]
    host_op = stuck(agent_operation(admin, _host(admin)))
    sign_in(page, live_server, admin)
    open_operation(page, live_server, host_op)
    expect(page.get_by_role("button", name="Retry", exact=True)).to_be_visible()
    shot(page, "needs-attention", width)
    gates(page, "needs attention", f"/operations/{host_op.pk}", width)
    expect(page.get_by_role("button", name="Succeeded")).to_have_count(0)
    page.get_by_role("button", name="Close as failed", exact=True).click()
    fail = dialog_of(page, "Close as failed")
    fail.get_by_role("button", name="Close as failed", exact=True).click()
    expect(fail.get_by_text("Write the note.")).to_be_visible()
    fail.get_by_role("textbox", name="Note").fill("Checked the server by hand.")
    fail.get_by_role("button", name="Close as failed", exact=True).click()
    expect(fail).to_have_count(0)
    body = detail(page, live_server, host_op)
    assert (body["state"], body["status"]) == ("failed", "Failed")


def _host(admin: Any) -> Any:
    from fleet.tests.agents_helpers import make_agent

    return make_agent()[0].host


def test_needs_attention_retries_a_new_run(page, live_server, ui_world, width):
    admin = ui_world["users"]["administrator"]
    op = stuck(agent_operation(admin, _host(admin)))
    sign_in(page, live_server, admin)
    open_operation(page, live_server, op)
    page.get_by_role("button", name="Retry", exact=True).click()
    page.wait_for_function("() => !document.body.innerText.includes('Needs attention')")
    assert detail(page, live_server, op)["state"] == "queued"
    assert OutboxEvent.objects.filter(operation=op, kind="start_workflow").count() == 2


def test_retry_is_refused_on_an_unknown_outcome_with_its_reason(page, live_server, ui_world, width):
    admin = ui_world["users"]["administrator"]
    from fleet.agents.models import AgentTask

    op, task = with_task(admin)
    AgentTask.objects.filter(pk=task.pk).update(
        needs_attention=True, attention_reason="interrupted"
    )
    stuck(op)
    sign_in(page, live_server, admin)
    open_operation(page, live_server, op)
    retry = page.get_by_role("button", name="Retry", exact=True)
    expect(retry).to_have_attribute("aria-disabled", "true")
    retry.hover()
    expect(page.get_by_role("tooltip")).to_contain_text(UNKNOWN)
    retry.click(force=True)
    assert detail(page, live_server, op)["state"] == "needs_attention"  # nothing was sent
    shot(page, "retry-refused", width)


def test_reconcile_a_blocked_lease(page, live_server, ui_world, width):
    admin = ui_world["users"]["administrator"]
    op, resource = blocked(admin)
    sign_in(page, live_server, admin)
    open_operation(page, live_server, op)
    page.get_by_role("button", name="Reconcile", exact=True).click()
    reconcile = dialog_of(page, "Reconcile lease")
    shot(page, "reconcile-dialog", width)
    gates(page, "reconcile dialog", f"/operations/{op.pk}", width)
    reconcile.get_by_role("button", name="Reconcile lease").click()
    expect(reconcile.get_by_text("Write the note.")).to_be_visible()
    assert detail(page, live_server, op)["blocked_resources"] == [resource]
    reconcile.get_by_role("textbox", name="Note").fill("Checked the host by hand.")
    reconcile.get_by_role("button", name="Reconcile lease").click()
    expect(reconcile).to_have_count(0)
    expect(page.get_by_role("button", name="Reconcile", exact=True)).to_have_count(0)
    assert detail(page, live_server, op)["blocked_resources"] == []


@pytest.mark.parametrize("role", ["developer", "functional_consultant"])
def test_buttons_a_role_may_not_use_are_refused_with_a_reason_and_forged_requests_fail(
    page, live_server, ui_world, width, role
):
    admin, user = ui_world["users"]["administrator"], ui_world["users"][role]
    waiting = request_as(admin, ui_world["envs"][0], f"u6b2-{role}-waiting")
    stuck_op = request_as(admin, ui_world["envs"][0], f"u6b2-{role}-stuck")
    for state in ("queued", "running", "needs_attention"):  # visible to the role, unlike a host
        services.transition(stuck_op, state)
    sign_in(page, live_server, user)
    open_operation(page, live_server, waiting)
    reject = page.get_by_role("button", name="Reject", exact=True)
    expect(reject).to_have_attribute("aria-disabled", "true")
    reject.hover()
    assert page.get_by_role("tooltip").inner_text().strip()
    expect(page.get_by_role("button", name="Retry", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Close as failed", exact=True)).to_have_count(0)
    open_operation(page, live_server, stuck_op)
    expect(page.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
    fail = page.get_by_role("button", name="Close as failed", exact=True)
    expect(fail).to_have_attribute("aria-disabled", "true")
    fail.hover()
    assert page.get_by_role("tooltip").inner_text().strip()
    open_operation(page, live_server, waiting)
    token = json.loads(page.locator("#start-data").text_content())["csrf_token"]
    headers = {"X-CSRFToken": token, "Content-Type": "application/json"}
    forged = {
        "developer": ("fail", {"note": "x"}),
        "functional_consultant": ("reject", {"reason": "x"}),
    }
    verb, payload = forged[role]
    target = stuck_op if verb == "fail" else waiting
    response = page.request.post(
        f"{live_server.url}/api/v1/models/operations.operation/{target.pk}/actions/{verb}",
        headers=headers,
        data=json.dumps(payload),
    )
    assert response.status in (403, 404), response.status
    assert Operation.objects.get(pk=target.pk).state in ("waiting_for_approval", "needs_attention")
    assert Role.objects.filter(key=role).exists()
