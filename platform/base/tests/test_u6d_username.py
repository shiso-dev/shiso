"""U6d: an administrator can change a person's username; sign-in follows it; nobody else can."""

import pytest
from django.core.exceptions import ValidationError
from django.test import Client as WebClient

from base.accounts import services
from base.accounts.models import User
from base.audit.models import AuditEvent

from .actions_helpers import actor
from .authority_helpers import world as world
from .invitations_grants_helpers import api_as, make_admin
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = pytest.mark.django_db


def person(username: str = "old-name") -> User:
    return User.objects.create_user(username, f"{username}@x.test", PASSWORD)


def sign_in(username: str) -> int:
    return (
        WebClient().post("/accounts/login/", {"login": username, "password": PASSWORD}).status_code
    )


def test_a_new_username_signs_in_and_the_old_one_does_not(world):
    target = person()
    assert sign_in("old-name") == 302
    api = api_as(make_admin("u6d-admin"))
    saved = api.patch(
        f"/api/v1/models/accounts.user/{target.pk}", {"username": "new-name"}, format="json"
    )
    assert saved.status_code == 200 and saved.json()["username"] == "new-name"
    assert sign_in("new-name") == 302
    assert sign_in("old-name") == 200  # the form again, with its error


def test_the_rename_is_audited_with_the_old_and_the_new_username(world):
    target = person()
    api_as(make_admin("u6d-admin")).patch(
        f"/api/v1/models/accounts.user/{target.pk}", {"username": "new-name"}, format="json"
    )
    event = AuditEvent.objects.filter(action="person.updated").latest("id")
    assert event.detail["username"] == "new-name"
    assert event.detail["previous_username"] == "old-name"
    assert event.detail["changed"] == "username"


@pytest.mark.parametrize("bad", ["", "has space", "semi;colon", "x" * 151])
def test_a_username_is_checked_like_the_create_form(world, bad):
    target = person()
    api = api_as(make_admin("u6d-admin"))
    response = api.patch(
        f"/api/v1/models/accounts.user/{target.pk}", {"username": bad}, format="json"
    )
    assert response.status_code == 400 and "username" in response.json()
    target.refresh_from_db()
    assert target.username == "old-name"


def test_a_taken_username_is_refused(world):
    target = person()
    person("taken")
    api = api_as(make_admin("u6d-admin"))
    response = api.patch(
        f"/api/v1/models/accounts.user/{target.pk}", {"username": "taken"}, format="json"
    )
    assert response.status_code == 400 and "username" in response.json()


def test_a_service_account_keeps_its_fixed_name(world):
    admin = make_admin("u6d-admin")
    sa = User.objects.create(username="svc-x", is_service_account=True, service_account_owner=admin)
    with pytest.raises(ValidationError) as caught:
        services.update_person(admin, sa, {"username": "svc-y"})
    assert "service account" in str(caught.value).lower()
    sa.refresh_from_db()
    assert sa.username == "svc-x"
    assert (
        api_as(admin).patch(f"/api/v1/models/accounts.user/{sa.pk}", {"username": "z"}).status_code
        == 404
    )


@pytest.mark.parametrize("role", ["developer", "functional_consultant"])
def test_only_an_administrator_changes_a_username(world, role):
    target = person()
    api = api_as(actor(world, role, make_admin("u6d-admin")))
    response = api.patch(
        f"/api/v1/models/accounts.user/{target.pk}", {"username": "new-name"}, format="json"
    )
    assert response.status_code in (403, 404)
    target.refresh_from_db()
    assert target.username == "old-name"
