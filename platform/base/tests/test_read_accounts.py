"""U3c C: administrator lists expose people and pending invitations, never credentials."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.accounts.models import AccountToken, User
from base.tracking import track

from .invitations_grants_helpers import api_as, make_admin, make_user
from .model_urls import model_url

pytestmark = pytest.mark.django_db


def test_people_and_pending_invitations_are_administrator_only():
    admin = make_admin()
    api = api_as(admin)
    response = api.post(
        "/api/v1/models/accounts.invitation/",
        {"username": "invited", "email": "i@example.com"},
        format="json",
    )
    assert response.status_code == 201 and "activation_url" in response.json()
    invited = User.objects.get(username="invited")
    token = invited.tokens.get()
    rows = api.get("/api/v1/models/accounts.invitation/").json()
    assert rows["count"] == 1
    assert set(rows["results"][0]) == {
        "id",
        "user",
        "username",
        "email",
        "created_at",
        "expires_at",
    }
    assert "activation_url" not in str(rows) and token.token_hash not in str(rows)
    for fields in (
        {"used_at": timezone.now()},
        {"expires_at": timezone.now() - timedelta(seconds=1)},
        {"purpose": "setup"},
    ):
        AccountToken.objects.filter(pk=token.pk).update(**fields)
        assert api.get("/api/v1/models/accounts.invitation/").json()["count"] == 0
        AccountToken.objects.filter(pk=token.pk).update(
            used_at=None, expires_at=timezone.now() + timedelta(hours=1), purpose="invite"
        )
    admin.first_name, admin.last_name = "Ayesha", "Khan"
    admin.save()
    track(admin, None)
    users = api.get("/api/v1/models/accounts.user/").json()
    assert api.get("/api/v1/models/accounts.user/", {"ordering": "date_joined"}).status_code == 400
    person = next(row for row in users["results"] if row["id"] == admin.pk)
    assert person == {
        "id": admin.pk,
        "username": admin.username,
        "display_name": "Ayesha Khan",
        "email": admin.email,
        "status": "Active",
        "access": "Administrator",
        "is_active": True,
        "inactive": False,
        "is_archived": False,
        "is_service_account": False,
        "last_login": None,
        "actions": {
            "edit": {"allowed": True},
            "set_permission": {
                "allowed": False,
                "reason": "An administrator's permissions are fixed. Change their access instead. "
                "A level set earlier applies again without the Administrator role.",
            },
            "deactivate": {"allowed": False, "reason": "You cannot deactivate yourself."},
            "reset_sign_in": {
                "allowed": False,
                "reason": "You cannot reset your own sign-in. Ask another administrator.",
            },
            "sign_out_everywhere": {"allowed": True},
        },
    }
    for user in (None, make_user("outsider")):
        from rest_framework.test import APIClient

        caller = api_as(user) if user else APIClient()
        for route in ("users", "invitations"):
            assert caller.get(model_url(route)).status_code == 403
    assert (
        api.post(
            "/api/v1/models/accounts.user/", {"username": "no-email"}, format="json"
        ).status_code
        == 400
    )


def test_people_and_invitations_query_budgets(django_assert_num_queries):
    api = api_as(make_admin())
    users = User.objects.bulk_create(
        [User(username=f"pending-{index}", is_active=False, password="!") for index in range(105)]
    )
    AccountToken.objects.bulk_create(
        [
            AccountToken(
                user=user,
                purpose="invite",
                token_hash=f"{index:064x}",
                expires_at=timezone.now() + timedelta(hours=1),
            )
            for index, user in enumerate(users)
        ]
    )
    for route in ("users", "invitations"):
        with CaptureQueriesContext(connection) as queries:
            # Newest first, so the page holds an inactive person like the big page does.
            first: dict[str, str | int] = {"page_size": 1, "ordering": "-id"}
            assert api.get(model_url(route), first).status_code == 200
        with django_assert_num_queries(len(queries)):
            response = api.get(model_url(route), {"page_size": 100})
            assert response.status_code == 200 and len(response.json()["results"]) == 100
