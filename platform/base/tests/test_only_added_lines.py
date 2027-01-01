"""A line for only what a person adds: never for a service account, which cannot add, and found
in the lists by the words of its access column."""

import pytest

from base.accounts.models import Grant, User

from .authority_helpers import world as world  # noqa: F401
from .invitations_grants_helpers import api_as, make_admin
from .test_add_clients_and_projects import adder

pytestmark = pytest.mark.django_db


def test_a_service_account_cannot_be_given_only_what_it_adds(world):
    owner = make_admin("boss")
    account = User.objects.create(
        username="svc", is_service_account=True, service_account_owner=owner
    )
    response = api_as(owner).post(
        "/api/v1/models/accounts.grant/",
        {"user": account.pk, "role": "developer", "only_added": True},
        format="json",
    )
    assert response.status_code == 400, response.content
    assert "A service account cannot add clients or projects" in str(response.json())
    assert not Grant.objects.filter(user=account).exists()


def test_the_access_column_is_found_by_what_it_reads(world):
    user = adder(world, "only_added")
    response = api_as(make_admin("boss")).get(
        "/api/v1/models/accounts.user/", {"search": "only what they add"}
    )
    assert response.status_code == 200, response.content
    rows = response.json()["results"]
    assert [(r["username"], r["access"]) for r in rows] == [
        (user.username, "Developer, only what they add")
    ]
