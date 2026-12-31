"""P10: service accounts and API tokens (real PostgreSQL)."""

import hashlib
import re
from datetime import timedelta

import pytest
from allauth.mfa.models import Authenticator
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import Client as WebClient
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts import services
from base.accounts.authority import AuthorityContext, visible_clients
from base.accounts.models import ApiToken, Grant, Role, User
from base.audit.models import AuditEvent
from base.tenancy.models import Client
from base.tracking import track

from .authority_helpers import world as world
from .invitations_grants_helpers import (
    api_as,
    make_admin,
    make_user,
    make_user_without_two_step,
    require_mfa_for,
)
from .mfa_helpers import add_totp
from .model_urls import TOKENS, token_url, tokens_of
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = pytest.mark.django_db

TOKEN_FORMAT = re.compile(r"^shiso_[0-9a-f]{8}_[A-Za-z0-9_-]{43}$")


def role(key: str) -> Role:
    return Role.objects.get(key=key)


def bearer(raw: str) -> APIClient:
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    return api


def names(response) -> set[str]:
    assert response.status_code == 200, response.content
    return {row["name"] for row in response.json()["results"]}


@pytest.fixture
def admin() -> User:
    return make_admin()


@pytest.fixture
def owner(world) -> User:
    """A human with developer grants on both clients."""
    user = make_user("owner")
    Grant.objects.create(user=user, role=role("developer"), client=world.a)
    Grant.objects.create(user=user, role=role("developer"), client=world.b)
    return user


def make_sa(admin: User, owner: User, *scopes) -> tuple[User, str, ApiToken]:
    """A service account with developer grants on `scopes` and one token."""
    sa = services.create_service_account(admin, owner, "ci")
    for scope in scopes:
        services.create_grant(admin, sa, role("developer"), scope)
    token, raw = services.issue_api_token(admin, sa)
    return sa, raw, token


# --- 1. the token is shown once and only its hash is stored ---------------------------------


def test_the_raw_token_is_returned_once_and_only_its_hash_is_stored(admin, owner, world):
    api = api_as(admin)
    sa_id = api.post(
        "/api/v1/models/accounts.serviceaccount/", {"name": "ci", "owner": owner.pk}, format="json"
    ).json()["id"]
    created = api.post(TOKENS, {"service_account": sa_id}, format="json")
    assert created.status_code == 201
    assert created["Cache-Control"] == "no-store"
    raw = created.json()["token"]
    prefix = created.json()["prefix"]
    assert TOKEN_FORMAT.match(raw) and raw.split("_")[1] == prefix

    row = ApiToken.objects.get()
    assert row.prefix == prefix
    assert row.token_hash == hashlib.sha256(raw.encode()).hexdigest()
    stored = str(ApiToken.objects.values().get())
    secret = raw.split("_", 2)[2]
    assert raw not in stored and secret not in stored

    listing = api.get(tokens_of(sa_id))
    assert listing.status_code == 200
    assert (
        listing.json()["results"][0]["prefix"] == prefix
        and listing.json()["results"][0]["last_used_at"] is None
    )
    text = listing.content.decode()
    assert raw not in text and secret not in text and "token_hash" not in text
    # expiry defaults to 90 days
    assert abs(row.expires_at - (timezone.now() + timedelta(days=90))) < timedelta(minutes=1)
    # and the token works: it reads exactly the client its account is given
    services.create_grant(admin, User.objects.get(pk=sa_id), role("developer"), world.a)
    assert names(bearer(raw).get("/api/v1/models/tenancy.client/")) == {"A"}


@pytest.mark.parametrize(
    "header",
    ["Bearer", "Bearer nonsense", "Bearer shiso_", "Bearer shiso_zzzzzzzz_x"],
)
def test_malformed_or_unknown_credentials_get_401(header):
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=header)
    response = api.get("/api/v1/models/tenancy.client/")
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == "Bearer"


def test_a_right_prefix_with_a_wrong_secret_is_401(admin, owner, world):
    _, raw, token = make_sa(admin, owner, world.a)
    forged = f"shiso_{token.prefix}_{'x' * 43}"
    assert bearer(forged).get("/api/v1/models/tenancy.client/").status_code == 401
    assert (
        bearer(raw).get("/api/v1/models/tenancy.client/").status_code == 200
    )  # the real one still works


# --- 2. revoked, expired, deactivated service account, deactivated owner -> 401 -------------


@pytest.mark.parametrize("how", ["revoked", "expired", "service_account", "owner"])
def test_a_token_stops_working(admin, owner, world, how):
    sa, raw, token = make_sa(admin, owner, world.a)
    api = api_as(admin)
    assert bearer(raw).get("/api/v1/models/tenancy.client/").status_code == 200
    if how == "revoked":
        assert api.delete(token_url(token.pk)).status_code == 204
    elif how == "expired":
        ApiToken.objects.filter(pk=token.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
    elif how == "service_account":
        assert (
            api.post(
                f"/api/v1/models/accounts.serviceaccount/{sa.pk}/actions/deactivate"
            ).status_code
            == 204
        )
    else:
        owner.is_active = False
        owner.save()
        track(owner, None)
    assert bearer(raw).get("/api/v1/models/tenancy.client/").status_code == 401


def test_issuing_rules(admin, owner, world):
    sa, _, _ = make_sa(admin, owner)
    now = timezone.now()
    with pytest.raises(ValidationError):
        services.issue_api_token(admin, sa, now - timedelta(days=1))
    with pytest.raises(ValidationError):
        services.issue_api_token(admin, sa, now + timedelta(days=366))
    token, _ = services.issue_api_token(admin, sa, now + timedelta(days=364))
    assert token.expires_at > now + timedelta(days=363)
    with pytest.raises(ValidationError):  # a human is not a service account
        services.issue_api_token(admin, owner)
    response = api_as(admin).post(
        TOKENS,
        {"service_account": sa.pk, "expires_at": (now + timedelta(days=400)).isoformat()},
        format="json",
    )
    assert response.status_code == 400
    with pytest.raises(ValidationError):  # the owner must be a real, active person
        services.create_service_account(admin, sa, "nested")


def test_last_used_is_written_at_most_once_a_minute(admin, owner, world):
    _, raw, token = make_sa(admin, owner, world.a)
    api = bearer(raw)
    api.get("/api/v1/models/tenancy.client/")
    first = ApiToken.objects.get(pk=token.pk).last_used_at
    assert first is not None
    api.get("/api/v1/models/tenancy.client/")
    assert ApiToken.objects.get(pk=token.pk).last_used_at == first  # no write
    ApiToken.objects.filter(pk=token.pk).update(last_used_at=first - timedelta(minutes=2))
    api.get("/api/v1/models/tenancy.client/")
    refreshed = ApiToken.objects.get(pk=token.pk).last_used_at
    assert refreshed is not None and refreshed >= first  # written again


# --- 3. a token scoped to client A cannot read client B (the P09 A01 checks) ----------------


def test_a01_token_scoped_to_a_cannot_reach_b(admin, owner, world):
    _, raw, _ = make_sa(admin, owner, world.a)
    api = bearer(raw)
    assert names(api.get("/api/v1/models/tenancy.client/")) == {"A"}
    assert names(api.get("/api/v1/models/tenancy.project/")) == {"A1", "A2"}
    assert names(api.get("/api/v1/models/tenancy.environment/")) == {"A1-prod", "A1-stg", "A2-stg"}
    for url in (
        f"/api/v1/models/tenancy.client/{world.b.pk}",
        f"/api/v1/models/tenancy.project/{world.b1.pk}",
        f"/api/v1/models/tenancy.environment/{world.envs['B1-prod'].pk}",
    ):
        assert api.get(url).status_code == 404
        assert api.patch(url, {"name": "x"}, format="json").status_code == 404
        assert api.delete(url).status_code == 404
    assert api.get(f"/api/v1/models/tenancy.project/?client={world.b.pk}").json()["results"] == []
    assert (
        api.get(f"/api/v1/models/tenancy.environment/?project={world.b1.pk}").json()["results"]
        == []
    )
    assert Client.objects.filter(pk=world.b.pk).exists()
    # in-scope objects are readable but a token cannot write (administrator only)
    assert api.get(f"/api/v1/models/tenancy.client/{world.a.pk}").status_code == 200
    patched = api.patch(f"/api/v1/models/tenancy.client/{world.a.pk}", {"name": "x"}, format="json")
    assert patched.status_code == 403


def test_a_service_account_with_an_intersection_of_project_scopes(admin, world):
    """Owner holds only project A1; a client-A grant on the SA still reaches only A1."""
    owner = make_user("owner")
    Grant.objects.create(user=owner, role=role("developer"), project=world.a1)
    _, raw, _ = make_sa(admin, owner, world.a)  # client A is visible to the owner as context
    api = bearer(raw)
    assert names(api.get("/api/v1/models/tenancy.client/")) == {"A"}
    assert names(api.get("/api/v1/models/tenancy.project/")) == {"A1"}
    assert names(api.get("/api/v1/models/tenancy.environment/")) == {"A1-prod", "A1-stg"}
    assert api.get(f"/api/v1/models/tenancy.project/{world.a2.pk}").status_code == 404


def test_an_administrator_owner_does_not_make_the_service_account_one(admin, world):
    sa, raw, _ = make_sa(admin, admin, world.a)
    assert names(bearer(raw).get("/api/v1/models/tenancy.client/")) == {"A"}
    services.create_grant(admin, sa, role("developer"), world.b)  # the owner sees everything
    assert names(bearer(raw).get("/api/v1/models/tenancy.client/")) == {"A", "B"}
    assert not AuthorityContext.for_user(sa).is_administrator


# --- 4. owner downgrade reduces the service account's scope ---------------------------------


def test_revoking_the_owners_grant_removes_that_scope_from_the_service_account(admin, owner, world):
    _, raw, _ = make_sa(admin, owner, world.a, world.b)
    api = bearer(raw)
    assert names(api.get("/api/v1/models/tenancy.client/")) == {"A", "B"}
    services.revoke_grant(admin, Grant.objects.get(user=owner, client=world.a))
    assert names(api.get("/api/v1/models/tenancy.client/")) == {"B"}
    assert api.get(f"/api/v1/models/tenancy.client/{world.a.pk}").status_code == 404
    assert api.get(f"/api/v1/models/tenancy.project/?client={world.a.pk}").json()["results"] == []


def test_an_expired_owner_grant_removes_that_scope_too(admin, owner, world):
    sa, _, _ = make_sa(admin, owner, world.a, world.b)
    Grant.objects.filter(user=owner, client=world.a).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert {c.name for c in visible_clients(AuthorityContext.for_user(sa))} == {"B"}


def test_a_deactivated_owner_leaves_the_service_account_with_nothing(admin, owner, world):
    sa, _, _ = make_sa(admin, owner, world.a)
    owner.is_active = False
    owner.save()
    track(owner, None)
    assert AuthorityContext.for_user(sa) == AuthorityContext(user_id=sa.pk)


def test_losing_mfa_costs_the_service_account_the_scope_it_took_from_an_mfa_role(
    admin, owner, world
):
    require_mfa_for("administrator", "developer")
    add_totp(owner)
    sa, raw, _ = make_sa(admin, owner, world.a)  # the service account itself has no TOTP
    assert not Authenticator.objects.filter(user=sa).exists()
    assert names(bearer(raw).get("/api/v1/models/tenancy.client/")) == {
        "A"
    }  # exempt from the TOTP gate
    Authenticator.objects.filter(user=owner).delete()  # the owner's MFA is reset
    refusal = {"detail": "You do not have permission to perform this action."}  # no name
    for url in ("/api/v1/models/tenancy.client/", f"/api/v1/models/tenancy.client/{world.a.pk}"):
        response = bearer(raw).get(url)
        assert (response.status_code, response.json()) == (403, refusal), url


def test_only_service_accounts_are_exempt_from_the_totp_gate(admin, owner, world):
    sa, _, _ = make_sa(admin, owner, world.a)
    require_mfa_for("administrator", "developer")
    Authenticator.objects.filter(user=owner).delete()
    assert services.active_grants(owner).count() == 0  # human without TOTP: gated
    assert services.active_grants(sa).count() == 1  # service account: exempt
    peer = make_user_without_two_step("peer")
    Grant.objects.create(user=peer, role=role("developer"), client=world.a)
    assert services.active_grants(peer).count() == 0


# --- grants for service accounts ------------------------------------------------------------


def test_a_service_account_can_never_be_an_administrator(admin, owner):
    sa, raw, _ = make_sa(admin, owner)
    with pytest.raises(ValidationError):
        services.create_grant(admin, sa, role("administrator"))
    response = api_as(admin).post(
        "/api/v1/models/accounts.grant/", {"user": sa.pk, "role": "administrator"}, format="json"
    )
    assert response.status_code == 400
    assert not Grant.objects.filter(user=sa).exists()
    # even if such a row were forced in, the account stays a non-administrator
    Grant.objects.create(user=sa, role=role("administrator"))
    assert not services.is_administrator(sa)
    assert AuthorityContext.for_user(sa) == AuthorityContext(user_id=sa.pk)
    assert bearer(raw).get("/api/v1/models/accounts.grant/").status_code == 403


def test_a_grant_outside_the_owners_scope_is_refused(admin, world):
    owner = make_user("owner")
    Grant.objects.create(user=owner, role=role("developer"), client=world.a)
    sa, _, _ = make_sa(admin, owner)
    for scope in (world.b, world.b1, world.envs["B1-prod"]):
        with pytest.raises(ValidationError):
            services.create_grant(admin, sa, role("developer"), scope)
    response = api_as(admin).post(
        "/api/v1/models/accounts.grant/",
        {"user": sa.pk, "role": "developer", "client": world.b.pk},
        format="json",
    )
    assert response.status_code == 400
    assert not Grant.objects.filter(user=sa).exists()
    services.create_grant(admin, sa, role("developer"), world.a1)  # inside the owner's scope


def test_the_database_enforces_the_owner_rule(admin, owner):
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.create(username="orphan", is_service_account=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.create(username="human", service_account_owner=owner)


# --- no password login ----------------------------------------------------------------------


def test_a_service_account_cannot_sign_in_with_a_password(admin, owner):
    sa, _, _ = make_sa(admin, owner)
    assert not sa.has_usable_password()
    sa.set_password(PASSWORD)  # even with a real password set, the sign-in refuses it
    sa.save()
    web = WebClient()
    response = web.post("/accounts/login/", {"login": sa.username, "password": PASSWORD})
    assert response.status_code == 200 and "_auth_user_id" not in web.session
    human = WebClient()
    response = human.post("/accounts/login/", {"login": owner.username, "password": PASSWORD})
    assert response.status_code == 302  # control: the same form signs a human in


# --- management is administrator-only and audited -------------------------------------------


def test_management_endpoints_are_administrator_only(admin, owner, world):
    sa, raw, token = make_sa(admin, owner, world.a)
    calls = [
        ("get", "/api/v1/models/accounts.serviceaccount/", None),
        ("post", "/api/v1/models/accounts.serviceaccount/", {"name": "x", "owner": owner.pk}),
        ("post", f"/api/v1/models/accounts.serviceaccount/{sa.pk}/actions/deactivate", None),
        ("get", tokens_of(sa.pk), None),
        ("post", TOKENS, {"service_account": sa.pk}),
        ("delete", token_url(token.pk), None),
    ]
    for client in (api_as(owner), bearer(raw)):  # a scoped human and a token
        for method, url, body in calls:
            assert getattr(client, method)(url, body, format="json").status_code == 403, url
    anonymous = APIClient()
    for method, url, body in calls:
        assert getattr(anonymous, method)(url, body, format="json").status_code == 403, url
    sa.refresh_from_db()
    token.refresh_from_db()
    assert sa.is_active and token.revoked_at is None
    assert User.objects.filter(is_service_account=True).count() == 1


def test_lifecycle_is_audited_without_secrets(admin, owner, world):
    sa = services.create_service_account(admin, owner, "ci")
    token, raw = services.issue_api_token(admin, sa)
    services.revoke_api_token(admin, token)
    services.deactivate_service_account(admin, sa)
    events = list(AuditEvent.objects.order_by("id"))
    assert [(e.actor, e.action, e.outcome) for e in events] == [
        (admin, "service_account.created", "success"),
        (admin, "api_token.issued", "success"),
        (admin, "api_token.revoked", "success"),
        (admin, "service_account.deactivated", "success"),
    ]
    assert events[0].detail == {"username": "svc-ci", "owner_id": owner.pk}
    assert events[1].detail["prefix"] == token.prefix
    everything = str(list(AuditEvent.objects.values()))
    assert raw not in everything and raw.split("_", 2)[2] not in everything
    assert token.token_hash not in everything


def test_denied_management_attempts_are_audited(admin, owner):
    sa, _, token = make_sa(admin, owner)
    before = AuditEvent.objects.count()
    for call in (
        lambda: services.create_service_account(owner, owner, "x"),
        lambda: services.issue_api_token(owner, sa),
        lambda: services.revoke_api_token(owner, token),
        lambda: services.deactivate_service_account(owner, sa),
    ):
        with pytest.raises(PermissionDenied):
            call()
    denied = AuditEvent.objects.order_by("id")[before:]
    assert [e.action for e in denied] == [
        "service_account.created",
        "api_token.issued",
        "api_token.revoked",
        "service_account.deactivated",
    ]
    assert {e.outcome for e in denied} == {"denied"}
    assert ApiToken.objects.get(pk=token.pk).revoked_at is None


# --- CSRF ------------------------------------------------------------------------------------


def test_token_requests_need_no_csrf_token_but_session_requests_do(admin, owner, world):
    sa, raw, _ = make_sa(admin, owner, world.a)
    body = {"user": owner.pk, "role": "developer"}
    strict = APIClient(enforce_csrf_checks=True)
    strict.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    refused = strict.post("/api/v1/models/accounts.grant/", body, format="json")
    assert refused.status_code == 403
    assert "CSRF" not in refused.json()["detail"]  # refused for being non-admin, not for CSRF
    event = AuditEvent.objects.get(action="api.denied")  # recorded for the token's account
    assert (event.actor, event.target_id) == (sa, "/api/v1/models/accounts.grant/")

    session = APIClient(enforce_csrf_checks=True)
    session.force_login(admin, backend="django.contrib.auth.backends.ModelBackend")
    csrf = session.post("/api/v1/models/accounts.grant/", body, format="json")
    assert csrf.status_code == 403 and "CSRF" in csrf.json()["detail"]


@pytest.mark.parametrize("header", [None, "Basic abc"])
def test_requests_without_a_bearer_token_keep_the_session_behaviour(header):
    api = APIClient()
    if header:
        api.credentials(HTTP_AUTHORIZATION=header)
    response = api.get("/api/v1/models/tenancy.client/")
    assert response.status_code == 403 and "WWW-Authenticate" not in response
