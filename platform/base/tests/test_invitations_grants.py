"""P07: invite-only accounts and scoped role grants (service layer and API, real PostgreSQL)."""

import hashlib
import re
import threading
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import Client as WebClient
from django.urls import URLPattern, URLResolver, get_resolver
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.test import APIClient

from base.accounts import services
from base.accounts.models import AccountToken, Grant, Role, User
from base.tenancy.models import Client, Environment, Project

from .authority_helpers import world as world
from .invitations_grants_helpers import (
    api_as,
    make_admin,
    make_user,
    make_user_without_two_step,
)
from .mfa_helpers import add_totp
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin() -> User:
    return make_admin()


@pytest.fixture
def acme() -> Client:
    return Client.objects.create(name="Acme", slug="acme")


@pytest.fixture
def developer(acme) -> User:
    """A user with a scoped developer grant but no administrator rights."""
    user = make_user("dev")
    Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=acme)
    return user


def all_routes(patterns=None, prefix="") -> list[str]:
    routes = []
    for p in patterns if patterns is not None else get_resolver().url_patterns:
        if isinstance(p, URLResolver):
            routes += all_routes(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern):
            routes.append(prefix + str(p.pattern))
    return routes


# --- no public sign-up -----------------------------------------------------------------------


def test_there_is_no_route_that_creates_a_user_without_an_invitation_token():
    routes = all_routes()
    # allauth mounts accounts/signup/ but its adapter closes it (test_mfa.py); no other route
    # looks like sign-up.
    assert [r for r in routes if re.search(r"sign-?up|regist|join", r, re.I)] == [
        "accounts/signup/"
    ]
    # The only routes that activate an account carry a token. The users endpoint lets an
    # administrator add a person who cannot sign in (inactive, no password); the invitation route
    # issues the token that activates them.
    assert [r for r in routes if "<str:token>" in r] == ["setup/<str:token>", "invite/<str:token>"]
    old = [r for r in routes if r.startswith("api/") and "user" in r and "models/" not in r]
    assert old == []  # the old per-person URLs are gone (decision 0156)
    # the generic routes: a person is created inactive with no password, and activated by token
    assert sorted(r for r in routes if r.startswith("api/v1/models/accounts.user")) == [
        "api/v1/models/accounts.user/",
        "api/v1/models/accounts.user/<int:pk>",
        "api/v1/models/accounts.user/<int:pk>/actions/<str:action>",
    ]


@pytest.mark.parametrize(
    "url,expected_status",
    [
        ("/signup", 405),
        ("/register", 405),
        ("/api/v1/models/accounts.user/", 403),
        ("/api/v1/models/accounts.invitation/", 403),
    ],
)
def test_anonymous_post_cannot_create_a_user(url, expected_status):
    response = APIClient().post(url, {"username": "x", "email": "x@example.com"}, format="json")
    assert response.status_code == expected_status
    assert not User.objects.filter(username="x").exists()


def test_unknown_invite_token_is_404():
    web = WebClient()
    assert web.get("/invite/not-a-real-token").status_code == 404
    assert web.post("/invite/not-a-real-token", {"new_password1": PASSWORD}).status_code == 404


# --- invitations ----------------------------------------------------------------------------


def invite(admin: User, username: str = "newbie") -> str:
    """Create an invitation through the API; return the raw token from the activation URL."""
    response = api_as(admin).post(
        "/api/v1/models/accounts.invitation/",
        {"email": f"{username}@example.com", "username": username},
        format="json",
    )
    assert response.status_code == 201, response.content
    assert response["Cache-Control"] == "no-store"
    match = re.fullmatch(r"http://localhost:8000/invite/(\S+)", response.json()["activation_url"])
    assert match
    return match.group(1)


def test_admin_invites_a_user_and_only_the_hash_is_stored(admin):
    raw = invite(admin)
    user = User.objects.get(username="newbie")
    assert not user.is_active
    assert not user.has_usable_password()

    token = AccountToken.objects.get(user=user)
    assert token.purpose == "invite"
    assert token.token_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert timedelta(hours=71) < token.expires_at - token.created_at <= timedelta(hours=72)

    stored = [
        str(v)
        for model in (User, AccountToken, Grant)
        for row in model.objects.values_list()
        for v in row
    ]
    assert raw not in "\n".join(stored)


def test_accepting_an_invitation_sets_password_activates_and_is_single_use(admin):
    raw = invite(admin)
    web = WebClient()
    assert web.get(f"/invite/{raw}").status_code == 200
    data = {"new_password1": PASSWORD, "new_password2": PASSWORD}
    response = web.post(f"/invite/{raw}", data)
    assert (response.status_code, response["Location"]) == (302, "/account-ready")

    user = User.objects.get(username="newbie")
    assert user.is_active
    assert user.check_password(PASSWORD)
    assert AccountToken.objects.get(user=user).used_at is not None
    assert b"Account ready" in web.get("/account-ready").content
    assert web.post(f"/invite/{raw}", data).status_code == 404  # reused
    assert web.get(f"/invite/{raw}").status_code == 404


def test_expired_invitation_is_404_and_changes_nothing(admin):
    raw = invite(admin)
    AccountToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    web = WebClient()
    assert web.get(f"/invite/{raw}").status_code == 404
    response = web.post(f"/invite/{raw}", {"new_password1": PASSWORD, "new_password2": PASSWORD})
    assert response.status_code == 404
    assert not User.objects.get(username="newbie").is_active


def test_a_token_only_works_at_the_url_of_its_own_purpose(admin):
    raw = invite(admin)
    assert WebClient().get(f"/setup/{raw}").status_code == 404
    AccountToken.objects.update(purpose="setup")
    assert WebClient().get(f"/invite/{raw}").status_code == 404
    assert WebClient().get(f"/setup/{raw}").status_code == 200


def test_invitation_with_a_taken_username_is_400(admin):
    invite(admin)
    response = api_as(admin).post(
        "/api/v1/models/accounts.invitation/",
        {"email": "other@example.com", "username": "newbie"},
        format="json",
    )
    assert response.status_code == 400
    assert User.objects.filter(username="newbie").count() == 1


# --- non-admins ------------------------------------------------------------------------------


def test_non_admin_is_denied_over_the_api(developer, acme):
    api = api_as(developer)
    grant = {"user": developer.pk, "role": "developer", "client": acme.pk}
    assert api.post("/api/v1/models/accounts.grant/", grant, format="json").status_code == 403
    invitation = {"email": "x@example.com", "username": "x"}
    assert (
        api.post("/api/v1/models/accounts.invitation/", invitation, format="json").status_code
        == 403
    )
    assert api.get("/api/v1/models/accounts.grant/").status_code == 403
    assert Grant.objects.filter(user=developer).count() == 1
    assert not User.objects.filter(username="x").exists()


def test_non_admin_is_denied_by_the_services(developer, acme):
    role = Role.objects.get(key="developer")
    existing = Grant.objects.get(user=developer)
    with pytest.raises(PermissionDenied):
        services.create_grant(developer, developer, role, acme)
    with pytest.raises(PermissionDenied):
        services.create_invitation(developer, "x@example.com", "x")
    with pytest.raises(PermissionDenied):
        services.revoke_grant(developer, existing)
    assert Grant.objects.filter(pk=existing.pk).exists()


def test_a_user_cannot_make_themselves_administrator(developer):
    with pytest.raises(PermissionDenied):
        services.create_grant(developer, developer, Role.objects.get(key="administrator"))
    assert not services.is_administrator(developer)


def test_roles_are_visible_to_any_authenticated_user_but_not_anonymous(developer):
    assert APIClient().get("/api/v1/roles").status_code == 403
    response = api_as(developer).get("/api/v1/roles")
    assert response.status_code == 200
    roles = {r["key"]: r["capabilities"] for r in response.json()["results"]}
    assert set(roles) == {
        "administrator",
        "developer",
        "operations",
        "functional_consultant",
    }
    assert (
        len(roles["developer"]) == 25
    )  # 16 of the matrix, two of 0049, add_servers (0117), receive_alerts (0170), Clear history,
    # manage_connections, add_clients (0120), take_over_incidents (0119), manage_servers
    assert roles["developer"]["manage_connections"] == "none"
    assert roles["developer"]["initiate_prod_deploy"] == "request"


# --- expiry ----------------------------------------------------------------------------------


def test_expired_grant_gives_no_access(acme):
    user = make_admin("lapsed")
    Grant.objects.filter(user=user).update(expires_at=timezone.now() - timedelta(seconds=1))
    scoped = Grant.objects.create(
        user=user,
        role=Role.objects.get(key="developer"),
        client=acme,
        expires_at=timezone.now() - timedelta(hours=1),
    )
    assert list(services.active_grants(user)) == []
    assert not services.is_administrator(user)
    assert api_as(user).get("/api/v1/models/accounts.grant/").status_code == 403
    scoped.expires_at = timezone.now() + timedelta(hours=1)
    scoped.save()
    assert list(services.active_grants(user)) == [scoped]


def test_unexpired_admin_grant_counts_and_inactive_users_do_not(admin):
    assert services.is_administrator(admin)
    Grant.objects.update(expires_at=timezone.now() + timedelta(days=1))
    assert services.is_administrator(admin)
    User.objects.filter(pk=admin.pk).update(is_active=False)
    admin.refresh_from_db()
    assert list(services.active_grants(admin)) == []
    assert not services.is_administrator(admin)


def test_superuser_flag_alone_is_not_administrator_authority():
    user = User.objects.create_superuser("super", "s@example.com", PASSWORD)
    assert not services.is_administrator(user)
    assert api_as(user).get("/api/v1/models/accounts.grant/").status_code == 403


# --- grant rules -----------------------------------------------------------------------------


def test_database_rejects_a_grant_with_two_scopes(acme):
    user = make_user("two")
    developer = Role.objects.get(key="developer")
    project = Project.objects.create(client=acme, name="ERP")
    env = Environment.objects.create(project=project, client=acme, name="dev", kind="development")
    with pytest.raises(IntegrityError, match="grant_at_most_one_scope"), transaction.atomic():
        Grant.objects.create(user=user, role=developer, client=acme, project=project)
    with pytest.raises(IntegrityError, match="grant_at_most_one_scope"), transaction.atomic():
        Grant.objects.create(user=user, role=developer, project=project, environment=env)
    assert Grant.objects.count() == 0


def test_unscoped_grant_is_allowed_only_for_administrators(admin):
    target = make_user_without_two_step("target")
    with pytest.raises(ValidationError, match="administrator role"):
        services.create_grant(admin, target, Role.objects.get(key="developer"))
    assert not Grant.objects.filter(user=target).exists()
    services.create_grant(admin, target, Role.objects.get(key="administrator"))
    assert not services.is_administrator(target)  # inert until the target enrols TOTP
    add_totp(target)
    assert services.is_administrator(target)


def test_admin_creates_lists_and_revokes_scoped_grants_over_the_api(admin, acme):
    target = make_user("target")
    api = api_as(admin)
    body = {"user": target.pk, "role": "operations", "client": acme.pk}
    response = api.post("/api/v1/models/accounts.grant/", body, format="json")
    assert response.status_code == 201, response.content
    created = response.json()
    assert created["role"] == "operations"
    assert created["client"] == acme.pk
    assert created["created_by"] == admin.pk
    assert created["id"] in [
        g["id"] for g in api.get("/api/v1/models/accounts.grant/").json()["results"]
    ]

    assert api.delete(f"/api/v1/models/accounts.grant/{created['id']}").status_code == 204
    assert not Grant.objects.filter(pk=created["id"]).exists()
    assert api.delete(f"/api/v1/models/accounts.grant/{created['id']}").status_code == 404


def test_grant_api_rejects_bad_input_with_400(admin, acme):
    target = make_user("target")
    project = Project.objects.create(client=acme, name="ERP")
    api = api_as(admin)

    def post(**extra: object) -> Response:
        return api.post(
            "/api/v1/models/accounts.grant/", {"user": target.pk, **extra}, format="json"
        )

    assert post(role="developer", client=acme.pk, project=project.pk).status_code == 400
    assert post(role="developer").status_code == 400  # unscoped non-administrator
    assert post(role="nonsense", client=acme.pk).status_code == 400
    past = (timezone.now() - timedelta(days=1)).isoformat()
    assert post(role="developer", client=acme.pk, expires_at=past).status_code == 400
    assert Grant.objects.filter(user=target).count() == 0


# --- last administrator ----------------------------------------------------------------------


def test_admin_cannot_revoke_their_own_last_administrator_grant(admin):
    only = Grant.objects.get(user=admin)
    with pytest.raises(ValidationError):
        services.revoke_grant(admin, only)
    assert Grant.objects.filter(pk=only.pk).exists()
    assert api_as(admin).delete(f"/api/v1/models/accounts.grant/{only.pk}").status_code == 400
    assert services.is_administrator(admin)


def test_an_expired_second_admin_grant_is_not_a_spare(admin):
    only = Grant.objects.get(user=admin)
    Grant.objects.create(user=admin, role=only.role, expires_at=timezone.now() - timedelta(days=1))
    with pytest.raises(ValidationError):
        services.revoke_grant(admin, only)


def test_scoped_administrator_grant_is_rejected(admin, acme):
    role = Grant.objects.get(user=admin).role
    with pytest.raises(ValidationError, match="without a scope"):
        services.create_grant(admin, make_admin("scoped"), role, acme)


def test_admin_may_leave_while_another_admin_remains(admin):
    other = make_admin("other")
    services.revoke_grant(admin, Grant.objects.get(user=admin))
    assert not services.is_administrator(admin)
    with pytest.raises(ValidationError):
        services.revoke_grant(other, Grant.objects.get(user=other))
    assert Grant.objects.filter(user=other, role__key="administrator").exists()


@pytest.mark.django_db(transaction=True)
def test_two_admins_revoking_each_other_at_once_leave_one_admin():
    a, b = make_admin("a"), make_admin("b")
    grant_a, grant_b = Grant.objects.get(user=a), Grant.objects.get(user=b)
    barrier, errors = threading.Barrier(2), []

    def revoke(actor: User, grant: Grant) -> None:
        barrier.wait()
        try:
            services.revoke_grant(actor, grant)
        except (ValidationError, PermissionDenied) as exc:
            errors.append(exc)
        finally:
            connection.close()

    threads = [
        threading.Thread(target=revoke, args=(a, grant_b)),
        threading.Thread(target=revoke, args=(b, grant_a)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(errors) == 1  # the second revoke sees its actor already revoked
    assert services.administrator_grants().count() == 1


def test_admin_can_revoke_a_spare_own_grant_and_other_users_grants(admin):
    first = Grant.objects.get(user=admin)
    spare = services.create_grant(admin, admin, first.role)
    services.revoke_grant(admin, spare)
    assert services.is_administrator(admin)

    other = make_admin("other")
    services.revoke_grant(admin, Grant.objects.get(user=other))
    assert not services.is_administrator(other)
    assert services.is_administrator(admin)


# --- forged requests (U6a): every endpoint of the settings screens, per non-administrator role ---


@pytest.mark.parametrize("role", ["developer", "functional_consultant"])
def test_forged_settings_requests_are_refused_even_with_session_and_csrf(world, role):
    """Valid session and CSRF token: only the role refuses. Covers every call the People and
    access, Roles and Service accounts screens make (extends the sweeps above and in
    test_service_accounts and test_role_levels)."""
    from .actions_helpers import actor

    admin = make_admin("forge-admin")
    user = actor(world, role, admin)
    grant = Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=world.a)
    dev_pk = Role.objects.get(key="developer").pk
    sa = services.create_service_account(admin, user, "forged")
    token, _raw = services.issue_api_token(admin, sa, None)
    api = APIClient(enforce_csrf_checks=True)
    api.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
    csrf = "a" * 32  # a valid token: the cookie and the header agree
    api.cookies["csrftoken"] = csrf
    sa_url = f"/api/v1/models/accounts.serviceaccount/{sa.pk}"
    calls = [
        ("get", "/api/v1/models/accounts.user/", None),
        ("get", f"/api/v1/models/accounts.user/{user.pk}", None),
        ("patch", f"/api/v1/models/accounts.user/{user.pk}", {"first_name": "Forged"}),
        ("get", "/api/v1/models/accounts.role/", None),
        ("patch", f"/api/v1/models/accounts.role/{dev_pk}", {"add_servers": "all"}),
        ("get", "/api/v1/models/accounts.invitation/", None),
        (
            "post",
            "/api/v1/models/accounts.invitation/",
            {"email": "f@example.com", "username": "forged-in"},
        ),
        ("get", "/api/v1/models/accounts.grant/", None),
        ("post", "/api/v1/models/accounts.grant/", {"user": user.pk, "role": "administrator"}),
        ("delete", f"/api/v1/models/accounts.grant/{grant.pk}", None),
        ("get", "/api/v1/role-capability-levels?role=developer", None),
        ("patch", "/api/v1/role-capability-levels",
         {"role": "developer", "levels": {"add_servers": "all"}}),
        ("get", "/api/v1/models/accounts.serviceaccount/", None),
        ("post", "/api/v1/models/accounts.serviceaccount/", {"name": "x", "owner": user.pk}),
        ("post", f"{sa_url}/deactivate", None),
        ("get", f"{sa_url}/tokens", None),
        ("post", f"{sa_url}/tokens", {}),
        ("delete", f"{sa_url}/tokens/{token.pk}", None),
    ]  # fmt: skip
    for method, url, body in calls:
        response = getattr(api, method)(url, body, format="json", HTTP_X_CSRFTOKEN=csrf)
        assert response.status_code in (403, 404), (role, method, url, response.status_code)
        assert "CSRF" not in str(response.content), (method, url)  # refused for the role
    assert Grant.objects.filter(pk=grant.pk).exists()
    assert not User.objects.filter(username="forged-in").exists()
    assert services.is_administrator(admin) and not services.is_administrator(user)
