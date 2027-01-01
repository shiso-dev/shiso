"""The role and end of the line on a project that somebody adds at a client that exists: from a
line that reaches that client, and never past what lets them see it."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from base.accounts.models import Grant, Role
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_user
from base.tests.test_add_clients_and_projects import lines_of, made_since, post_project
from mail.models import Message

pytestmark = pytest.mark.django_db
SOON, LATER = timedelta(days=3), timedelta(days=30)


def added(world: Any, *lines: tuple[str, str, timedelta | None]) -> tuple[str, Any]:
    """The role and end of the line for a project added at client A by who has these lines:
    role, place and how long it lasts, in the order they were given."""
    user = make_user("adder")
    now = timezone.now()
    places = {"A1": {"project": world.a1}, "B": {"client": world.b}}
    for role, place, lasts in lines:
        Grant.objects.create(
            user=user,
            role=Role.objects.get(key=role),
            expires_at=now + lasts if lasts else None,
            **places[place],
        )
    before = lines_of(user)
    response = post_project(user, world.a.pk)
    assert response.status_code == 201, response.content
    [new] = made_since(user, before)
    return new.role.key, new.expires_at - now if new.expires_at else None


def near(found: timedelta | None, expected: timedelta | None) -> bool:
    if found is None or expected is None:
        return found is expected
    return abs(found - expected) < timedelta(minutes=1)


@pytest.mark.parametrize("swapped", (False, True))
@pytest.mark.parametrize(
    "here,elsewhere",
    [
        (("developer", "A1", SOON), ("functional_consultant", "B", None)),
        (("functional_consultant", "A1", None), ("developer", "B", None)),
    ],
    ids=["ends-as-here", "role-as-here"],
)
def test_a_line_that_reaches_the_client_decides(world, here, elsewhere, swapped):
    lines = (elsewhere, here) if swapped else (here, elsewhere)
    role, lasts = added(world, *lines)
    assert role == here[0]
    assert near(lasts, here[2])


@pytest.mark.parametrize("swapped", (False, True))
@pytest.mark.parametrize(
    "seen,adding,expected",
    [(SOON, None, SOON), (SOON, LATER, SOON), (LATER, SOON, SOON), (None, LATER, LATER)],
    ids=["no-end", "ends-later", "ends-sooner", "seen-for-good"],
)
def test_a_line_from_elsewhere_ends_no_later_than_the_sight_of_the_client(
    world, seen, adding, expected, swapped
):
    lines = [("operations", "A1", seen), ("developer", "B", adding)]
    role, lasts = added(world, *(reversed(lines) if swapped else lines))
    assert role == "developer"
    assert near(lasts, expected)


def test_the_history_says_that_they_added_it(world):
    added(world, ("developer", "A1", None))
    body = Message.objects.filter(body__contains="New").values_list("body", flat=True).get()
    assert body == "Developer on New (project) granted, because they added it"
