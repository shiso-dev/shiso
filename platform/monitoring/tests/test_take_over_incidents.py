"""The permission Take over incidents: who may acknowledge an incident, what the others are told,
and that nothing else moves with it (decision 119)."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.authority import AuthorityContext
from base.accounts.models import Grant, PersonCapability, Role, RoleCapability, User
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.tests.agents_helpers import make_host
from monitoring.recipients import recipients_for

from .alerts_helpers import make_incident

pytestmark = pytest.mark.django_db
PERMISSION = "take_over_incidents"
LIST = "/api/v1/models/monitoring.incident/"
NOTE = {"note": "Looking at it"}
REFUSAL = "Only people with the permission Take over incidents can acknowledge this."
QUIET = {"allowed": False, "reason": REFUSAL, "hidden": True, "quiet": True}
ROLES = ("administrator", "operations", "developer", "functional_consultant", "nobody")
STATES = ("open", "acknowledged", "recovered")
PLACES = ("staging", "production", "other", "server")


def person(name: str, role: str | None, own: str | None = None, **scope: Any) -> User:
    if role == "administrator":
        user = make_admin(name)
    else:
        user = make_user(name)
        if role and role != "nobody":
            Grant.objects.create(user=user, role=Role.objects.get(key=role), **scope)
    if own is not None:
        PersonCapability.objects.create(user=user, capability=PERMISSION, level=own)
    return user


def incidents(world: Any, state: str = "open") -> dict[str, Any]:
    return {
        "staging": make_incident(environment=world.envs["A1-stg"], subject="stg", state=state),
        "production": make_incident(environment=world.envs["A1-prod"], subject="prod", state=state),
        "other": make_incident(environment=world.envs["B1-stg"], subject="other", state=state),
        "server": make_incident(
            host=make_host(), event_type="agent_offline", subject="server", state=state
        ),
    }


def take(user: User, incident: Any) -> int:
    url = f"{LIST}{incident.pk}/actions/acknowledge"
    return api_as(user).post(url, NOTE, format="json").status_code


def action_of(user: User, incident: Any) -> dict[str, Any]:
    response = api_as(user).get(f"{LIST}{incident.pk}")
    assert response.status_code == 200, response.content
    return dict(response.json()["actions"]["acknowledge"])


def expected(role: str, place: str, state: str) -> int:
    if role == "nobody":
        return 403
    if role != "administrator" and place in ("other", "server"):
        return 404
    if role == "functional_consultant":
        return 403
    return 200 if state == "open" else 409


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("role", ROLES)
def test_who_takes_over_which_incident(world, role, state):
    user = person("who", role, client=world.a)
    rows = incidents(world, state)
    offered = {
        place: action_of(user, row)["allowed"]
        for place, row in rows.items()
        if expected(role, place, state) not in (403, 404) or role == "functional_consultant"
        if not (role == "functional_consultant" and place in ("other", "server"))
    }
    assert offered == {
        place: state == "open" and role != "functional_consultant" for place in offered
    }
    got = {place: take(user, row) for place, row in rows.items()}
    assert got == {place: expected(role, place, state) for place in PLACES}
    for place, row in rows.items():
        row.refresh_from_db()
        assert row.state == ("acknowledged" if got[place] == 200 else state), place


@pytest.mark.parametrize("place,reached", [("project", (200, 200)), ("environment", (200, 404))])
def test_a_developer_takes_over_only_inside_the_assignment(world, place, reached):
    scope = {"project": world.a1} if place == "project" else {"environment": world.envs["A1-stg"]}
    user = person("dev", "developer", **scope)
    rows = incidents(world)
    assert (take(user, rows["staging"]), take(user, rows["production"])) == reached
    assert take(user, rows["other"]) == 404


def test_the_roles_have_the_default_levels_and_each_lists_it(world):
    stored = dict(
        RoleCapability.objects.filter(capability=PERMISSION).values_list("role__key", "level")
    )
    assert stored == {
        "administrator": "all",
        "operations": "assigned",
        "developer": "assigned",
        "functional_consultant": "none",
    }
    admin = make_admin()
    target = person("target", "developer", client=world.a)
    rows = api_as(admin).get(f"/api/v1/models/accounts.user/{target.pk}").json()["permissions"]
    listed = [row["capability"] for row in rows]
    assert PERMISSION in listed
    assert abs(listed.index(PERMISSION) - listed.index("receive_alerts")) == 1
    roles = api_as(admin).get("/api/v1/roles?page_size=100").json()["results"]
    assert all(PERMISSION in role["capabilities"] for role in roles)


@pytest.mark.parametrize(
    "role,own,status",
    [
        ("developer", "none", 403),
        ("operations", "none", 403),
        ("functional_consultant", "assigned", 200),
        ("functional_consultant", "all", 200),
    ],
)
def test_a_persons_own_value_wins_over_the_role(world, role, own, status):
    user = person("own", role, own, client=world.a)
    rows = incidents(world)
    assert take(user, rows["staging"]) == status
    # "All" on a line for one client is all of that client, never another one
    assert take(user, rows["other"]) == 404


def test_only_this_permission_is_asked_not_receive_alerts(world):
    rows = incidents(world)
    receives = person("receives", "developer", client=world.a, own="none")
    PersonCapability.objects.create(user=receives, capability="receive_alerts", level="all")
    assert take(receives, rows["staging"]) == 403
    quiet = person("deaf", "operations", client=world.a)
    PersonCapability.objects.create(user=quiet, capability="receive_alerts", level="none")
    assert take(quiet, rows["staging"]) == 200


def test_developers_get_no_new_alerts(world):
    user = person("dev", "developer", client=world.a)
    row = incidents(world)["staging"]
    assert action_of(user, row) == {"allowed": True}
    assert user.pk not in {told.pk for told in recipients_for(row)}


def test_permission_and_place_come_from_the_same_line(world):
    user = person("two", "developer", client=world.a)
    Grant.objects.create(
        user=user, role=Role.objects.get(key="functional_consultant"), client=world.b
    )
    rows = incidents(world)
    assert action_of(user, rows["other"]) == QUIET
    assert take(user, rows["other"]) == 403
    assert take(user, rows["staging"]) == 200


@pytest.mark.parametrize("gone", ["ended", "deactivated"])
def test_an_ended_line_or_a_deactivated_person_takes_over_nothing(world, gone):
    user = person("gone", "developer", client=world.a)
    row = incidents(world)["staging"]
    assert action_of(user, row) == {"allowed": True}
    if gone == "ended":
        Grant.objects.filter(user=user).update(expires_at=timezone.now() - timedelta(minutes=1))
    else:
        User.objects.filter(pk=user.pk).update(is_active=False)
        user = User.objects.get(pk=user.pk)
    assert take(user, row) == 403
    row.refresh_from_db()
    assert row.state == "open"


@pytest.mark.parametrize(
    "owner_role,status",
    [("administrator", 200), ("developer", 200), ("functional_consultant", 403)],
)
def test_a_service_account_holds_it_only_as_far_as_its_owner_does(world, owner_role, status):
    owner = person("owner", owner_role, client=world.a)
    service = User.objects.create(
        username="svc", is_service_account=True, service_account_owner=owner
    )
    Grant.objects.create(user=service, role=Role.objects.get(key="developer"), client=world.a)
    assert take(service, incidents(world)["staging"]) == status


def test_who_may_only_read_is_told_why_on_an_open_incident_only(world):
    user = person("fc", "functional_consultant", client=world.a)
    open_one = make_incident(environment=world.envs["A1-stg"], subject="one")
    closed = make_incident(environment=world.envs["A1-stg"], subject="two", state="recovered")
    assert action_of(user, open_one) == QUIET
    assert not action_of(user, closed).get("quiet")
    response = api_as(user).post(f"{LIST}{open_one.pk}/actions/acknowledge", NOTE, format="json")
    assert response.status_code == 403
    assert response.json()["detail"] == REFUSAL


def test_the_name_of_who_took_it_over_is_shown_not_the_user_name(world):
    user = person("omar.farooq", "operations", client=world.a)
    User.objects.filter(pk=user.pk).update(first_name="Omar", last_name="Farooq")
    user.refresh_from_db()
    row = incidents(world)["staging"]
    assert take(user, row) == 200
    api = api_as(make_admin())
    assert api.get(f"{LIST}{row.pk}").json()["acknowledged_by_name"] == "Omar Farooq"
    listed = api.get(LIST + "?page_size=100").json()["results"]
    assert [r["acknowledged_by_name"] for r in listed if r["id"] == row.pk] == ["Omar Farooq"]
    history = api.get(f"/api/v1/mail/threads/monitoring.incident/{row.pk}/messages/")
    assert history.status_code == 200, history.content
    values = {
        value
        for entry in history.json()["results"]
        for change in entry["changes"]
        for value in change.values()
    }
    # the entry's author keeps the user name beside the full one; a changed value shows the name
    assert "Omar Farooq" in values
    assert "omar.farooq" not in values


def test_it_counts_the_same_from_now_on_when_the_role_is_changed(world):
    user = person("dev", "developer", client=world.a)
    row = incidents(world)["staging"]
    changed = RoleCapability.objects.filter(role__key="developer", capability=PERMISSION)
    assert changed.update(level="none") == 1
    assert take(user, row) == 403
    assert not AuthorityContext.for_user(user, PERMISSION).environment_ids
