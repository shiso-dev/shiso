"""M06-3 verdict blocker 4: a person with two grants on two clients has the rights of the grant
that covers the incident's own client, never the best of both. Also: editing a mute is not a 500."""

from types import SimpleNamespace
from typing import Any

import pytest

from base.accounts.models import Grant, Role, User
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_user

from .alerts_helpers import make_incident

pytestmark = pytest.mark.django_db
LIST = "/api/v1/models/monitoring.incident/"
MUTES = "/api/v1/models/monitoring.alertmute/"
NOTE = {"note": "On it"}


def two_clients(world: SimpleNamespace, role_b: str) -> tuple[User, Any, Any]:
    """Operations (view_inventory + receive_alerts) on A; `role_b` on B; one incident on each."""
    user = make_user("both")
    Grant.objects.create(user=user, role=Role.objects.get(key="operations"), client=world.a)
    if role_b == "blind":  # a custom role with no capability at all
        role = Role.objects.create(key="blind", name="Blind")
    else:
        role = Role.objects.get(key=role_b)
    Grant.objects.create(user=user, role=role, client=world.b)
    return (
        user,
        make_incident(environment=world.envs["A1-stg"], subject="A down"),
        make_incident(environment=world.envs["B1-stg"], subject="B down"),
    )


def test_another_clients_incidents_are_not_listed_or_found_when_that_grant_cannot_view(world):
    user, mine, theirs = two_clients(world, "blind")
    api = api_as(user)
    rows = api.get(LIST + "?page_size=100").json()["results"]
    assert {row["subject"] for row in rows} == {"A down"}
    assert api.get(f"{LIST}{mine.pk}").status_code == 200
    assert api.get(f"{LIST}{theirs.pk}").status_code == 404


def test_another_clients_incident_cannot_be_acknowledged_when_that_grant_cannot_view(world):
    user, mine, theirs = two_clients(world, "blind")
    api = api_as(user)
    denied = api.post(f"{LIST}{theirs.pk}/actions/acknowledge", NOTE, format="json")
    assert denied.status_code == 404
    theirs.refresh_from_db()
    assert theirs.state == "open"
    assert api.post(f"{LIST}{mine.pk}/actions/acknowledge", NOTE, format="json").status_code == 200


def test_acknowledge_needs_receive_alerts_on_that_incidents_own_client(world):
    """Operations on A, a consultant (sees, receives no alerts) on B: B's incident is visible, the
    Acknowledge action is not allowed and a post is refused."""
    user, mine, theirs = two_clients(world, "functional_consultant")
    api = api_as(user)
    one = api.get(f"{LIST}{theirs.pk}")
    assert one.status_code == 200
    assert one.json()["actions"]["acknowledge"]["allowed"] is False
    assert api.get(f"{LIST}{mine.pk}").json()["actions"]["acknowledge"]["allowed"] is True
    denied = api.post(f"{LIST}{theirs.pk}/actions/acknowledge", NOTE, format="json")
    assert denied.status_code == 403
    theirs.refresh_from_db()
    assert theirs.state == "open"


def test_a_person_cannot_mute_a_client_they_cannot_view_but_can_mute_their_own(world):
    user, _, _ = two_clients(world, "blind")
    api = api_as(user)
    assert api.post(MUTES, {"environment": world.envs["B1-stg"].pk}, format="json").status_code in (
        400,
        403,
        404,
    )
    assert (
        api.post(MUTES, {"environment": world.envs["A1-stg"].pk}, format="json").status_code == 201
    )


def test_editing_a_mute_never_answers_500(world):
    """A mute is set or removed. Either it is refused (403/405) or the edit works (200)."""
    user, _, _ = two_clients(world, "blind")
    api = api_as(user)
    made = api.post(MUTES, {"environment": world.envs["A1-stg"].pk}, format="json").json()
    edited = api.patch(
        f"{MUTES}{made['id']}", {"environment": None, "project": world.a1.pk}, format="json"
    )
    assert edited.status_code in (200, 403, 405), edited.content
    same = api.put(f"{MUTES}{made['id']}", {"environment": world.envs["A1-stg"].pk}, format="json")
    assert same.status_code in (200, 403, 405), same.content
