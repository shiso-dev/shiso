"""The setting "The approver must be someone else" (decision 0181 point 3): what a person meets on
the API, at a retry and on the Configuration page."""

from typing import Any

import pytest

from base.accounts import action_reasons
from base.accounts import services as account_services
from base.accounts.models import Grant, PersonCapability, Role, User
from base.configurable import PROTECTS_SHISO
from base.configuration import services as configuration
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.tests.approvals_helpers import URL, events, grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import (
    api_as,
    make_admin,
    make_user,
    make_user_without_two_step,
)
from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.operations_helpers import client_target, env_target
from base.tests.production_approval_code_helpers import setup as setup
from fleet.operations import approvals, services
from fleet.operations.models import Approval, Operation, OutboxEvent

from .agents_helpers import make_agent
from .approvals_helpers import approve, state
from .operations_helpers import create
from .u6b1_retry_helpers import agent_operation, stuck

pytestmark = pytest.mark.django_db

KEY = "fleet.approver_must_differ"
SENTENCE = "Waits for somebody else who may approve, because you asked for it."
FEW = (
    "Fewer than two people can approve everywhere. "
    "Then an operation that the only approver asks for cannot be approved. "
    "Give somebody else the permission to approve everywhere, or switch this off."
)
NOBODY = action_reasons.SELF_APPROVAL_NOBODY


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


@pytest.fixture(autouse=True)
def _no_production_code(monkeypatch):
    monkeypatch.setattr(approvals, "involves_production", lambda operation: False)


def switch(on: bool) -> None:
    row = Setting.objects.get(key=KEY)
    configuration.change(make_user("changer"), row, "true" if on else "false")


def act(user: Any, op: Operation, verb: str, **payload: Any) -> Any:
    return api_as(user).post(f"{URL}{op.pk}/actions/{verb}", payload, format="json")


def offered(user: Any, op: Operation) -> list[dict[str, Any]]:
    """`actions` as the page of the operation and as the list give them."""
    api = api_as(user)
    detail = api.get(f"{URL}{op.pk}").json()
    [row] = [r for r in api.get(URL).json()["results"] if r["id"] == str(op.pk)]
    return [detail["actions"], row["actions"]]


def test_the_setting_is_a_security_switch_off_by_default_with_one_value_for_everybody():
    row = Setting.objects.get(key=KEY)
    assert (row.type, row.default, row.sensitive) == ("bool", "false", True)
    assert row.label == "The approver must be someone else" and row.help
    assert (row.section, row.levels) == ("", [])  # on the Configuration page, no own values
    assert KEY in PROTECTS_SHISO
    assert settings_value(KEY) is False


@pytest.mark.parametrize("sent", [None, "000000", "valid"], ids=["no code", "wrong code", "valid"])
def test_s1_an_own_production_request_is_refused_before_the_code(setup, monkeypatch, sent):
    monkeypatch.undo()  # the real production class, with its code
    admin, secret, world = setup
    op = create(admin, [env_target(world.envs["A1-prod"])], "k")
    switch(True)
    code = code_at(secret) if sent == "valid" else sent
    with clock():
        response = act(admin, op, "approve", plan_revision=1, **({"code": code} if code else {}))
    assert response.status_code == 403, response.content
    assert response.json()["detail"] == NOBODY  # nobody else is there
    assert not Approval.objects.exists()
    assert state(op) == "waiting_for_approval"
    assert events("approval.denied").count() == 1


def test_s2_another_administrator_approves_it(world):
    admin, other = make_admin(), make_admin("other")
    op = create(admin, [client_target(world.a)], "k")
    switch(True)
    assert approve(other, op).status_code == 200
    assert state(op) == "queued"
    assert [a.approver for a in Approval.objects.all()] == [other]


def test_s3_the_owner_of_a_requesting_service_account_counts_as_the_requester(world):
    owner, other = make_admin("owner"), make_admin("other")
    sa = account_services.create_service_account(owner, owner, "ci")
    account_services.create_grant(owner, sa, Role.objects.get(key="developer"), scope=world.a)
    op = create(sa, [client_target(world.a)], "k")
    switch(True)
    refused = approve(owner, op)
    assert refused.status_code == 403 and SENTENCE in refused.content.decode()
    assert approve(sa, op).status_code == 403
    assert approve(other, op).status_code == 200


def test_s6_a_retry_drops_the_self_approval_and_waits_again():
    admin = make_admin()
    agent, _ = make_agent()
    operation = stuck(agent_operation(admin, agent.host))  # self-approved while off
    signals = OutboxEvent.objects.filter(operation=operation, kind="approval_signal")
    assert signals.count() == 1
    switch(True)
    response = act(admin, operation, "retry")
    assert response.status_code == 200, response.content
    assert response.json()["state"] == "waiting_for_approval"
    assert signals.count() == 1
    old = Approval.objects.get()
    assert (old.invalidation_reason, old.invalidated_at is None) == ("approver_is_requester", False)
    [event] = events("approval.invalidated")
    assert (event.actor, event.detail["reason"]) == (admin, "approver_is_requester")
    # t6: after switching off the requester approves afresh
    switch(False)
    assert approve(admin, operation).status_code == 200
    assert signals.count() == 2
    assert approvals.current_valid_approval(operation) != old


@pytest.mark.parametrize("who", ["plain", "developer"])
def test_s8_only_an_administrator_changes_the_setting(world, who):
    person = make_user(who)
    if who == "developer":
        grant(person, "developer", client=world.a)
    row = Setting.objects.get(key=KEY)
    url = f"/api/v1/models/configuration.setting/{row.pk}"
    assert api_as(person).patch(url, {"value": "true"}, format="json").status_code in (403, 404)
    forget()
    assert settings_value(KEY) is False


def test_t2_the_button_is_greyed_with_its_reason_for_the_requester_only(world):
    admin, other = make_admin(), make_admin("other")
    op = create(admin, [client_target(world.a)], "k")
    switch(True)
    for shown in offered(admin, op):
        assert shown["approve"] == {"allowed": False, "reason": SENTENCE}  # not hidden
        assert shown["reject"] == {"allowed": True}
    for shown in offered(other, op):
        assert shown["approve"] == shown["reject"] == {"allowed": True}


@pytest.mark.parametrize(
    ("verb", "payload", "after"),
    [
        ("reject", {"reason": "Wrong."}, "rejected"),
        ("cancel", {"reason": "Not needed."}, "canceled"),
        ("revise", {"arguments": {"message": "better"}}, "waiting_for_approval"),
    ],
)
def test_t3_the_requester_still_rejects_cancels_and_revises(world, verb, payload, after):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    switch(True)
    response = act(admin, op, verb, **payload)
    assert response.status_code == 200, response.content
    assert state(op) == after


def test_t4_the_role_and_the_state_are_said_first(world):
    dev, admin = make_user("dev"), make_admin()
    grant(dev, "developer", client=world.a)
    op = create(dev, [client_target(world.a)], "k")
    switch(True)
    assert offered(dev, op)[0]["approve"]["reason"] == action_reasons.APPROVAL
    own = create(admin, [client_target(world.a)], "k2")
    services.transition(own, "canceled")
    said = action_reasons.DECIDED_TOO_LATE["canceled"]
    assert offered(admin, own)[0]["approve"]["reason"] == said


def test_t5_on_and_off_again_while_it_waits(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    switch(True)
    assert approve(admin, op).status_code == 403
    switch(False)
    assert approve(admin, op).status_code == 200
    assert state(op) == "queued"


def test_t8_another_persons_earlier_approval_still_counts(world):
    admin, other = make_admin(), make_admin("other")
    op = create(admin, [client_target(world.a)], "k")
    given = approvals.approve_operation(other, op, 1)
    switch(True)
    assert approvals.current_valid_approval(op) == given


def test_the_approve_service_reads_the_setting_anew(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    assert settings_value(KEY) is False  # cached
    Setting.objects.filter(key=KEY).update(value="true")  # changed by another process
    assert approve(admin, op).status_code == 403


def test_the_page_says_a_self_approval_counts_only_once_the_work_has_begun(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    approvals.approve_operation(admin, op, 1)
    switch(True)

    def counts() -> bool:
        [shown] = api_as(admin).get(f"{URL}{op.pk}").json()["approvals"]
        return bool(shown["valid"])

    assert state(op) == "queued" and counts() is False
    services.transition(op, "running")
    assert counts() is True


def warned(admin: Any) -> str:
    row = Setting.objects.get(key=KEY)
    shown = api_as(admin).get(f"/api/v1/models/configuration.setting/{row.pk}").json()
    return str(shown["warning"])


def test_t11_with_fewer_than_two_approving_administrators_it_saves_and_warns(world):
    admin = make_admin()
    assert warned(admin) == ""  # off
    switch(True)
    assert warned(admin) == FEW
    bare = make_user_without_two_step("no-two-step")
    grant(bare, "administrator")
    robot = account_services.create_service_account(admin, admin, "robot")
    grant(robot, "administrator")  # create_grant refuses it; a row that exists still counts not
    gone = make_admin("gone")
    User.objects.filter(pk=gone.pk).update(is_active=False)
    assert warned(admin) == FEW
    make_admin("second")
    assert warned(admin) == ""


def test_a_person_with_the_permission_counts_whatever_the_role(world):
    admin = make_admin()
    switch(True)
    other = make_user("approving-developer")
    add_totp(other)
    grant(other, "developer", client=world.a)
    grant(other, "developer", client=world.b)
    assert warned(admin) == FEW  # the role does not approve
    PersonCapability.objects.create(user=other, capability="approve_prod_change", level="all")
    assert warned(admin) == ""
    Grant.objects.filter(user=other, client=world.b).delete()
    assert warned(admin) == FEW  # not everywhere any more


def test_the_requester_is_told_who_can_approve_and_how_to_get_out(world):
    admin = make_admin()
    op = create(admin, [client_target(world.a)], "k")
    switch(True)

    def said() -> tuple[str, str]:
        shown = api_as(admin).get(f"{URL}{op.pk}").json()
        return shown["approval_note"], shown["actions"]["approve"]["reason"]

    assert said() == (NOBODY, NOBODY)
    assert approve(admin, op).status_code == 403
    make_admin("second")
    assert said() == (SENTENCE, SENTENCE)


def test_t12_switching_it_is_audited_with_old_and_new():
    switch(True)
    switch(False)
    changes = events("setting.changed").order_by("id")
    assert [(e.detail["key"], e.detail["old"], e.detail["new"]) for e in changes] == [
        (KEY, "false", "true"),
        (KEY, "true", "false"),
    ]
