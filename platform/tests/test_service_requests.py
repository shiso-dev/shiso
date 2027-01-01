"""Who may restart, start and stop an Odoo, who may ask for it, and who may say yes. A request
is an operation that waits for another person who may do it themselves.
Everything goes through the API."""

# ruff: noqa: F811
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts.models import PersonCapability, User
from base.audit.models import AuditEvent
from base.configuration import services as configuration
from base.configuration import values
from base.configuration.models import Setting
from base.tenancy.models import Environment
from base.tests.authority_helpers import grant
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import (
    api_as,
    make_admin,
    make_user,
    make_user_without_two_step,
    require_mfa_for,
)
from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.operations_helpers import env_target
from base.tests.test_service_accounts import make_sa
from fleet.operations import approvals
from fleet.operations.actions import ACTIONS
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent
from tests.test_service_control_ends import done, nothing_starts
from workflows import activities
from workflows.tests.service_control_helpers import host, make_runtime
from workflows.tests.service_control_helpers import one_connection as one_connection

pytestmark = pytest.mark.django_db
S = Operation.State
URL = "/api/v1/models/operations.operation/"
VERBS = ["restart", "start", "stop"]
CHANGED = "What you may do here has changed. Open the window again."
ROLES = {
    "consultant": "functional_consultant",
    "developer": "developer",
    "operations": "operations",
}
# what the API answers: (status, state, is_request)
RUNS = (202, "queued", False)
ASKS = (202, "waiting_for_approval", True)
TODAY = (202, "waiting_for_approval", False)
NO = (403, None, None)


def service_operations() -> Any:
    """Without the scans, which the made-up services bring with them."""
    return Operation.objects.filter(action_type__startswith="core.service.")


class Team:
    """Client A's environments, each with its own Odoo service on one server, and its people."""

    def __init__(self, world: Any) -> None:
        self.world = world
        self.host = host()
        make_agent(host=self.host)
        self.envs = {
            "dev": Environment.objects.create(
                project=world.a1, client=world.a, name="A1-dev", kind="development"
            ),
            "stg": world.envs["A1-stg"],
            "prod": world.envs["A1-prod"],
            "unsure": world.envs["A2-stg"],  # nobody knows whether its service is separate
        }
        for kind, env in self.envs.items():
            isolation = "unknown" if kind == "unsure" else None
            make_runtime(self.host, f"odoo-{kind}.service", [env], isolation)
        self.secrets: dict[int, str] = {}
        self.codes = 0

    def person(
        self, name: str, role: str, client: Any = None, totp: bool = True, **levels: str
    ) -> User:
        """`levels` are the person's own exceptions: restart="all", approve="all"."""
        user = make_user(name) if totp else make_user_without_two_step(name)
        if role == "administrator":
            grant(user, role)
        else:
            grant(user, ROLES[role], client=client or self.world.a)
        for short, level in levels.items():
            capability = {"restart": "restart_service", "approve": "approve_prod_change"}[short]
            PersonCapability.objects.create(user=user, capability=capability, level=level)
        if totp:
            self.secrets[user.pk] = add_totp(user)
        return user

    def ask(
        self, user: Any, env: str = "stg", verb: str = "restart", key: str = "", **body: Any
    ) -> Any:
        payload = {
            "action_type": f"core.service.{verb}",
            "action_version": 1,
            "targets": [env_target(self.envs[env])],
            "arguments": {},
        } | body
        key = key or f"{user.pk}-{env}-{verb}-{Operation.objects.count()}"
        return api_as(user).post(URL, payload, format="json", HTTP_IDEMPOTENCY_KEY=key)

    def request(self, user: Any, env: str = "stg", **body: Any) -> Operation:
        """An operation that this person can only ask for."""
        response = self.ask(user, env, **body)
        assert outcome(user, response) == ASKS, response.content
        return Operation.objects.get(pk=response.json()["id"])

    def approve(
        self, user: User, operation: Operation, revision: int = 1, code: bool = True
    ) -> Any:
        url = f"{URL}{operation.pk}/actions/approve"
        body: dict[str, Any] = {"plan_revision": revision}
        self.codes += 1
        with clock(self.codes):
            if code and user.pk in self.secrets:
                body["code"] = code_at(self.secrets[user.pk], self.codes)
            return api_as(user).post(url, body, format="json")


def outcome(user: Any, response: Any) -> tuple[int, str | None, bool | None]:
    if response.status_code != 202:
        return (response.status_code, None, None)
    page = api_as(user).get(f"{URL}{response.json()['id']}").json()
    return (202, page["state"], page.get("is_request"))


def state(operation: Operation) -> str:
    return Operation.objects.get(pk=operation.pk).state


def page(user: Any, operation: Operation) -> dict[str, Any]:
    data: dict[str, Any] = api_as(user).get(f"{URL}{operation.pk}").json()
    return data


def may_approve(user: Any, operation: Operation) -> bool:
    return bool(page(user, operation).get("actions", {}).get("approve", {}).get("allowed", False))


def run(operation: Operation, approval_id: int) -> list[dict[str, Any]]:
    """Start the approved operation as the worker does; its steps."""
    assert activities.begin_execution(str(operation.pk), approval_id, 1) == ""
    found = activities.run_action(str(operation.pk)) or {}
    steps: list[dict[str, Any]] = found.get("steps", [found])  # one step comes on its own
    return steps


@pytest.fixture
def team(world) -> Team:
    return Team(world)


# --- the case table -----------------------------------------------------------------------------

PLACES = ["dev", "stg", "prod", "unsure"]
TABLE = {
    # who, own level of "Control services": development, staging, production, separation unknown
    ("consultant", None): (ASKS, ASKS, ASKS, ASKS),
    ("developer", None): (RUNS, RUNS, ASKS, ASKS),
    ("operations", None): (RUNS, RUNS, TODAY, TODAY),
    ("administrator", None): (RUNS, RUNS, TODAY, TODAY),
    ("consultant", "none"): (NO, NO, NO, NO),
    ("developer", "none"): (NO, NO, NO, NO),
    ("operations", "none"): (NO, NO, NO, NO),
    ("developer", "request"): (ASKS, ASKS, ASKS, ASKS),
    ("consultant", "assigned"): (RUNS, RUNS, TODAY, TODAY),
    ("consultant", "assigned_nonprod"): (RUNS, RUNS, ASKS, ASKS),
    ("consultant", "all"): (RUNS, RUNS, TODAY, TODAY),
}


@pytest.mark.parametrize(("who", "level"), TABLE)
def test_who_does_it_who_asks_for_it_and_who_may_not(team, who, level):
    person = team.person("p", who, **({"restart": level} if level else {}))
    expected = {(env, v): result for env, result in zip(PLACES, TABLE[who, level], strict=True)
                for v in VERBS}  # fmt: skip
    got = {(env, v): outcome(person, team.ask(person, env, v)) for env, v in expected}
    assert got == expected


def test_a_server_is_never_asked_for(team):
    for who in ("consultant", "developer"):
        person = team.person(who, who)
        response = team.ask(
            person,
            key=who,
            targets=[{"type": "host", "id": team.host.pk}],
            arguments={"unit": "odoo-stg.service"},
        )
        assert response.status_code in (400, 403), response.content
    assert not service_operations().exists()


def test_only_the_three_service_actions_can_be_requested():
    requestable = {k for k, a in ACTIONS.items() if getattr(a, "can_be_requested", False)}
    assert requestable == {f"core.service.{v}" for v in VERBS}


def test_an_environment_the_person_cannot_see_answers_like_one_that_does_not_exist(team):
    consultant = team.person("fc", "consultant")
    team.request(consultant)
    unseen, missing = team.world.envs["B1-stg"].pk, 10**12
    make_runtime(team.host, "odoo-b.service", [team.world.envs["B1-stg"]])
    answers = [
        team.ask(consultant, key=f"k{pk}", targets=[{"type": "environment", "id": pk}], reason="x")
        for pk in (unseen, missing)
    ]
    assert answers[0].status_code == 400
    assert (answers[0].status_code, answers[0].content) == (
        answers[1].status_code,
        answers[1].content,
    )
    stranger = team.person("fcb", "consultant", client=team.world.b)
    assert team.ask(stranger).status_code == 400
    assert service_operations().count() == 1


def test_a_service_shared_with_another_client_refuses_the_request_in_the_plans_words(team):
    other = team.world.envs["B1-stg"]
    make_runtime(team.host, "odoo-both.service", [team.envs["stg"], other])
    response = team.ask(team.person("fc", "consultant"))
    text = response.content.decode()
    assert response.status_code == 400 and "shared by more than one environment" in text, text
    assert "B1-stg" not in text
    assert not service_operations().exists()


def test_a_server_with_two_clients_plans_only_the_askers_service(team):
    make_runtime(team.host, "odoo-b.service", [team.world.envs["B1-stg"]])
    operation = team.request(team.person("fc", "consultant"))
    effects = operation.plan_revisions.get().content["effects"]
    assert [e["args"]["unit"] for e in effects] == ["odoo-stg.service"]
    foreign = team.person("devb", "developer", client=team.world.b)
    assert api_as(foreign).get(f"{URL}{operation.pk}").status_code == 404
    assert team.approve(foreign, operation).status_code in (403, 404)
    assert state(operation) == S.WAITING_FOR_APPROVAL


def test_a_service_account_controls_no_service_and_asks_for_none(team):
    admin = make_admin()
    owner = team.person("owner", "developer")
    _, raw, _ = make_sa(admin, owner, team.world.a)  # developer grants
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    body = {"action_type": "core.service.restart", "action_version": 1, "arguments": {}}
    got = {}
    for env in ("stg", "prod"):
        payload = body | {"targets": [env_target(team.envs[env])]}
        got[env] = api.post(URL, payload, format="json", HTTP_IDEMPOTENCY_KEY=env).status_code
    assert got == {"stg": 403, "prod": 403}
    team.request(team.person("fc", "consultant"))  # a person can
    assert service_operations().count() == 1


# --- who may say yes ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "who", "levels", "expected"),
    [
        # outside production: whoever may do it, "Approve production" is not needed
        ("stg", "developer", {}, 200),
        ("stg", "operations", {}, 200),
        ("dev", "developer", {}, 200),
        ("stg", "consultant", {}, 403),
        ("stg", "operations", {"restart": "none", "approve": "all"}, 403),
        ("stg", "developer", {"restart": "request"}, 403),
        # production: both rights
        ("prod", "operations", {"approve": "all"}, 200),
        ("prod", "operations", {}, 403),  # may do it, may not approve production
        ("prod", "operations", {"restart": "none", "approve": "all"}, 403),
        ("prod", "developer", {"approve": "all"}, 403),  # does not reach production services
        ("unsure", "operations", {"approve": "all"}, 200),
        ("unsure", "developer", {}, 403),
    ],
)
def test_a_request_is_answered_by_another_person_who_may_do_it(team, env, who, levels, expected):
    operation = team.request(team.person("fc", "consultant"), env)
    other = team.person("other", who, **levels)
    assert may_approve(other, operation) is (expected == 200)
    response = team.approve(other, operation)
    assert response.status_code == expected, response.content
    assert state(operation) == (S.QUEUED if expected == 200 else S.WAITING_FOR_APPROVAL)


def test_a_person_of_another_client_cannot_answer(team):
    operation = team.request(team.person("fc", "consultant"))
    foreign = team.person("opsb", "operations", client=team.world.b, approve="all")
    assert team.approve(foreign, operation).status_code in (403, 404)
    assert state(operation) == S.WAITING_FOR_APPROVAL


@pytest.mark.parametrize("must_differ", [False, True])
def test_nobody_approves_their_own_request_also_after_their_level_was_raised(team, must_differ):
    row = Setting.objects.get(key="fleet.approver_must_differ")
    configuration.change(make_user("changer"), row, "true" if must_differ else "false")
    values.forget()
    requester = team.person("fc", "consultant")
    operation = team.request(requester)
    PersonCapability.objects.create(user=requester, capability="restart_service", level="all")
    assert may_approve(requester, operation) is False
    assert team.approve(requester, operation).status_code == 403
    assert not operation.approvals.exists()
    assert page(requester, operation)["is_request"] is True  # a raised level changes nothing
    assert team.approve(team.person("dev", "developer"), operation).status_code == 200


def test_the_owner_of_a_service_account_cannot_approve_what_it_asked(team):
    owner = team.person("owner", "developer")
    operation = team.request(team.person("fc", "consultant"))
    account, _, _ = make_sa(make_admin(), owner, team.world.a)
    Operation.objects.filter(pk=operation.pk).update(principal=account)  # no API makes this
    assert team.approve(owner, operation).status_code == 403
    assert team.approve(team.person("dev", "developer"), operation).status_code == 200


@pytest.mark.parametrize("env", ["dev", "stg", "prod"])
def test_answering_a_request_asks_for_a_fresh_two_step_code(team, env):
    operation = team.request(team.person("fc", "consultant"), env)
    approver = team.person("ops", "operations", approve="all")
    response = team.approve(approver, operation, code=False)
    assert response.status_code == 400 and "code" in response.json(), response.content
    assert page(approver, operation)["needs_code"] is True
    assert state(operation) == S.WAITING_FOR_APPROVAL


def test_without_two_step_sign_in_a_request_cannot_be_approved(team):
    require_mfa_for("administrator")  # else who has no two-step sign-in reads nothing at all
    operation = team.request(team.person("fc", "consultant"))
    response = team.approve(team.person("dev", "developer", totp=False), operation)
    assert response.status_code == 400, response.content
    assert "Set up two-step sign-in first." in response.content.decode()
    assert state(operation) == S.WAITING_FOR_APPROVAL


# --- from asking to running ----------------------------------------------------------------------


def test_an_approved_request_runs_and_without_an_approval_it_never_does(team):
    operation = team.request(team.person("fc", "consultant"))
    assert activities.begin_execution(str(operation.pk), 0, 1) != ""
    Operation.objects.filter(pk=operation.pk).update(state=S.QUEUED)
    assert activities.begin_execution(str(operation.pk), 0, 2) != ""  # also when queued
    assert state(operation) != S.RUNNING
    Operation.objects.filter(pk=operation.pk).update(state=S.WAITING_FOR_APPROVAL)
    assert team.approve(team.person("dev", "developer"), operation).status_code == 200
    plan = run(operation, operation.approvals.get().pk)
    assert done(operation, plan[0])["outcome"] == "succeeded"


@pytest.mark.parametrize("when", ["before the start", "before the step"])
def test_when_the_approver_loses_the_right_nothing_starts(team, when):
    operation = team.request(team.person("fc", "consultant"))
    first = team.person("dev", "developer")
    assert team.approve(first, operation).status_code == 200
    approval = operation.approvals.get()
    plan = run(operation, approval.pk) if when == "before the step" else []
    PersonCapability.objects.create(user=first, capability="restart_service", level="request")
    assert approvals.approval_is_valid(approval) is False
    assert page(first, operation)["approvals"][0]["valid"] is False
    if plan:
        nothing_starts(operation, plan[0])
        return
    assert activities.begin_execution(str(operation.pk), approval.pk, 1) != ""
    assert state(operation) != S.RUNNING
    second = team.person("dev2", "developer")
    assert team.approve(second, operation).status_code == 200
    assert run(operation, operation.approvals.get(approver=second).pk)


def test_an_approval_of_production_ends_when_the_right_to_approve_production_is_lost(team):
    operation = team.request(team.person("fc", "consultant"), "prod")
    approver = team.person("ops", "operations", approve="all")
    assert team.approve(approver, operation).status_code == 200
    PersonCapability.objects.filter(user=approver).delete()
    approval = operation.approvals.get()
    assert approvals.approval_is_valid(approval) is False
    assert activities.begin_execution(str(operation.pk), approval.pk, 1) != ""


def test_a_level_raised_after_asking_lets_a_colleague_approve_but_not_the_asker(team):
    operation = team.request(team.person("fc", "consultant"))
    colleague = team.person("fc2", "consultant")
    assert team.approve(colleague, operation).status_code == 403
    PersonCapability.objects.create(
        user=colleague, capability="restart_service", level="assigned_nonprod"
    )
    assert team.approve(colleague, operation).status_code == 200


def test_an_approval_counts_for_exactly_the_plan_it_was_given_for(team):
    requester = team.person("fc", "consultant")
    operation = team.request(requester)
    approver = team.person("dev", "developer")
    assert team.approve(approver, operation).status_code == 200
    approval = operation.approvals.get()
    make_runtime(team.host, "odoo-second.service", [team.envs["stg"]])
    assert approvals.revise_plan(requester, operation, {}).number == 2
    assert state(operation) == S.WAITING_FOR_APPROVAL
    assert page(requester, operation)["is_request"] is True
    assert activities.begin_execution(str(operation.pk), approval.pk, 1) != ""
    assert activities.begin_execution(str(operation.pk), 0, 2) != ""
    assert team.approve(approver, operation, revision=1).status_code == 409
    assert team.approve(approver, operation, revision=2).status_code == 200


def test_the_requester_may_cancel_it(team):
    requester = team.person("fc", "consultant")
    operation = team.request(requester)
    response = api_as(requester).post(
        f"{URL}{operation.pk}/actions/cancel",
        {"reason": "not today"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="c",
    )
    assert response.status_code == 200, response.content
    assert state(operation) == S.CANCELED


def test_a_request_is_rejected_by_who_may_approve_it(team):
    operation = team.request(team.person("fc", "consultant"))

    def reject(user: User) -> int:
        url = f"{URL}{operation.pk}/actions/reject"
        body = {"reason": "not now"}
        return api_as(user).post(url, body, format="json", HTTP_IDEMPOTENCY_KEY="r").status_code

    assert reject(team.person("fc2", "consultant")) == 403
    assert reject(team.person("dev", "developer")) == 200
    assert state(operation) == S.REJECTED


# --- the reason, the same request twice, what the window said -----------------------------------


def test_the_reason_is_shown_on_the_operation_and_stays_out_of_the_audit(team):
    requester = team.person("fc", "consultant")
    operation = team.request(requester, reason="The printing hangs")
    assert page(requester, operation)["reason"] == "The printing hangs"
    assert page(team.person("dev", "developer"), operation)["reason"] == "The printing hangs"
    detail = AuditEvent.objects.get(action="operation.created").detail
    assert detail.get("request") is True
    assert "printing" not in str(detail)


def test_who_does_it_may_give_a_reason_and_is_no_request(team):
    developer = team.person("dev", "developer")
    response = team.ask(developer, reason="deploy")
    assert outcome(developer, response) == RUNS
    assert page(developer, service_operations().get())["reason"] == "deploy"
    assert "request" not in AuditEvent.objects.get(action="operation.created").detail


def test_a_reason_is_at_most_500_characters_and_only_for_services(team):
    requester = team.person("fc", "consultant")
    assert team.request(requester, reason="x" * 500)
    assert team.ask(requester, reason="x" * 501).status_code == 400
    other = team.ask(
        make_admin(),
        action_type="noop.echo",
        arguments={"message": "hi"},
        targets=[{"type": "client", "id": team.world.a.pk}],
        reason="why",
    )
    assert other.status_code == 400, other.content
    assert service_operations().count() == 1


def test_two_equal_clicks_make_one_operation_and_another_reason_is_a_conflict(team):
    requester = team.person("fc", "consultant")
    first = team.ask(requester, key="click", reason="one")
    again = team.ask(requester, key="click", reason="one")
    assert first.status_code == 202 and again.status_code in (200, 202), first.content
    assert first.json()["id"] == again.json()["id"]
    assert team.ask(requester, key="click", reason="two").status_code == 409
    assert team.ask(requester, key="click").status_code == 409
    assert service_operations().count() == 1


def test_an_empty_reason_is_the_same_request_as_none(team):
    developer = team.person("dev", "developer")
    assert team.ask(developer, key="k").status_code == 202
    assert team.ask(developer, key="k", reason="").status_code in (200, 202)


def test_a_key_of_a_request_is_not_the_key_of_doing_it(team):
    developer = team.person("dev", "developer")
    assert team.ask(developer, key="k", as_request=False).status_code == 202
    assert team.ask(developer, key="k", as_request=True).status_code == 409


@pytest.mark.parametrize(
    ("who", "as_request", "expected"),
    [("consultant", True, ASKS), ("developer", False, RUNS),
     ("consultant", False, None), ("developer", True, None)],
)  # fmt: skip
def test_what_the_window_said_is_what_happens(team, who, as_request, expected):
    person = team.person("p", who)
    response = team.ask(person, as_request=as_request)
    if expected:
        assert outcome(person, response) == expected, response.content
    else:
        assert response.status_code == 409 and CHANGED in response.content.decode()
        assert not service_operations().exists()


# --- the words, the list of what waits, what does not change ------------------------------------


def note(user: Any, operation: Operation) -> str:
    return str(page(user, operation)["approval_note"])


GENERIC = {
    "stg": "Waits for somebody else who may control services here.",
    "prod": "Waits for somebody else who may control services and approve production changes here.",
}


def named(team: Team, first: str, last: str, **levels: str) -> None:
    user = team.person(first.lower(), "operations", None, True, **levels)
    User.objects.filter(pk=user.pk).update(first_name=first, last_name=last)


@pytest.mark.parametrize("env", GENERIC)
def test_a_request_names_who_can_answer_it_to_who_may_see_people(team, env):
    requester = team.person("fc", "consultant")
    named(team, "Ana", "Costa", approve="all")
    named(team, "Ben", "Okafor", approve="all")
    operation = team.request(requester, env)
    assert note(requester, operation) == GENERIC[env]
    # an administrator sees people and may approve too; being named to themselves is left open
    said = note(make_admin(), operation)
    assert said.startswith("Waits for ") and "Ana Costa" in said and "Ben Okafor" in said, said


def test_at_most_three_are_named(team):
    requester = team.person("fc", "consultant")
    names = ["Ana", "Ben", "Cyd", "Dee", "Eli"]
    for first in names:
        named(team, first, "Costa")
    said = note(make_admin(), team.request(requester))
    assert said.startswith("Waits for "), said
    assert said.endswith((" and 2 more.", " and 3 more.")), said
    assert sum(f"{first} Costa" in said for first in names) <= 3


def test_a_request_that_nobody_can_answer_says_so(team):
    requester = team.person("fc", "consultant")
    operation = team.request(requester, "prod")
    assert note(requester, operation) == (
        "Nobody can approve this at the moment. An administrator can give somebody the permission."
    )


def test_a_developer_finds_a_consultants_request_among_what_waits(team):
    operation = team.request(team.person("fc", "consultant"))
    developer = team.person("dev", "developer")
    listed = api_as(developer).get("/api/v1/attention?page_size=100").content.decode()
    assert str(operation.pk) in listed
    assert may_approve(developer, operation) is True


def test_an_operation_that_needs_an_approval_today_is_no_request_and_is_approved_as_before(team):
    ops = team.person("ops", "operations")
    response = team.ask(ops, "prod")
    assert response.status_code == 202, response.content
    operation = service_operations().get()
    assert not page(ops, operation).get("is_request")
    assert team.approve(team.person("dev", "developer"), operation).status_code == 403
    admin = make_admin()
    team.secrets[admin.pk] = add_totp_of(admin)
    assert team.approve(ops, operation).status_code == 403  # no right to approve production
    assert team.approve(admin, operation).status_code == 200
    assert operation.approvals.get().expires_at > timezone.now()


@pytest.mark.parametrize("must_differ", [False, True])
def test_an_administrators_own_production_restart_is_as_before(team, must_differ):
    row = Setting.objects.get(key="fleet.approver_must_differ")
    configuration.change(make_user("changer"), row, "true" if must_differ else "false")
    values.forget()
    admin = make_admin()
    team.secrets[admin.pk] = add_totp_of(admin)
    response = team.ask(admin, "prod")
    assert response.status_code == 202, response.content
    operation = service_operations().get()
    assert team.approve(admin, operation).status_code == (403 if must_differ else 200)


def test_an_approved_request_runs_also_when_the_requester_lost_the_right(team):
    """The approver answers for it, as for every approved operation."""
    requester = team.person("fc", "consultant")
    operation = team.request(requester)
    PersonCapability.objects.create(user=requester, capability="restart_service", level="none")
    assert team.approve(team.person("dev", "developer"), operation).status_code == 200
    plan = run(operation, operation.approvals.get().pk)
    assert done(operation, plan[0])["outcome"] == "succeeded"


def add_totp_of(admin: User) -> str:
    """A secret this test knows, in place of the one `make_admin` gave."""
    from allauth.mfa.models import Authenticator

    Authenticator.objects.filter(user=admin).delete()
    return add_totp(admin)
