"""P08: allauth login, TOTP and recovery codes, and SHISO's rule that MFA-required grants are
inert until the user has a TOTP authenticator. Everything goes through allauth's real views."""

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.utils import decrypt
from django.db import IntegrityError, transaction
from django.test import Client as WebClient

from base.accounts import services
from base.accounts.models import User
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.tenancy.models import Client

from .invitations_grants_helpers import require_mfa_for
from .mfa_flow_helpers import ACTIVATE, AUTHENTICATE, logged_in, login, make_user
from .mfa_helpers import add_totp, clock, code_at
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = pytest.mark.django_db

REAUTHENTICATE = "/accounts/reauthenticate/"


def open_activation(client: WebClient):
    """allauth asks for the password once more before adding an authenticator."""
    response = client.get(ACTIVATE)
    assert (response.status_code, response["Location"].split("?")[0]) == (302, REAUTHENTICATE)
    assert client.get(response["Location"]).status_code == 200
    assert client.post(response["Location"], {"password": PASSWORD}).status_code == 302
    return client.get(ACTIVATE)


def enrol(client: WebClient) -> str:
    """Enrol TOTP through allauth's activation view at the fixed clock; return the secret."""
    assert open_activation(client).status_code == 200
    secret = client.session["mfa.totp.secret"]
    with clock():
        response = client.post(ACTIVATE, {"code": code_at(secret)})
    assert response.status_code == 302, response.content
    return str(secret)


def sign_in_with_code(user: User, code: str, steps: int = 0) -> tuple[WebClient, int]:
    """Password step, then the MFA step with `code` at the clock `steps` periods after NOW."""
    client = WebClient()
    response = client.post("/accounts/login/", {"login": user.username, "password": PASSWORD})
    assert response["Location"] == AUTHENTICATE
    with clock(steps):
        response = client.post(AUTHENTICATE, {"code": code})
    if response.status_code == 302:  # a correct code: the browser follows on to finish sign-in
        client.get(response["Location"])
    return client, response.status_code


@pytest.fixture
def admin() -> User:
    return make_user("boss", "administrator")


# --- 1. an administrator without MFA reaches only enrolment ---------------------------------


def test_admin_without_mfa_can_log_in_but_only_reach_enrolment(admin):
    client = login(admin)
    assert logged_in(client)
    assert not services.is_administrator(admin)
    assert services.mfa_enrolment_required(admin)

    for url in ["/", "/account-ready", "/accounts/password/change/", "/no/such/page"]:
        response = client.get(url)
        assert (response.status_code, response["Location"]) == (302, ACTIVATE), url

    activation = open_activation(client)
    assert activation.status_code == 200
    assert "code" in activation.context["form"].fields
    assert client.get("/accounts/2fa/").status_code == 200
    assert client.get("/healthz").status_code == 200
    assert client.post("/accounts/logout/").status_code == 302


def test_browser_icon_request_does_not_reload_totp_activation(admin):
    # Each GET of the activation page makes a new TOTP secret; a redirected icon request
    # would replace the secret the person just scanned, so every code is then "incorrect".
    response = login(admin).get("/favicon.ico")
    assert response.get("Location") != ACTIVATE


@pytest.mark.parametrize(
    "url",
    ["/api/v1/roles", "/api/v1/models/accounts.grant/", "/api/v1/models/accounts.invitation/"],
)
def test_api_gets_403_json_not_a_redirect_while_enrolment_is_pending(admin, url):
    response = login(admin).get(url)
    assert response.status_code == 403
    assert response["Content-Type"] == "application/json"
    assert "MFA" in response.json()["detail"]


def test_admin_authority_starts_once_totp_is_enrolled(admin):
    client = login(admin)
    enrol(client)
    assert services.is_administrator(admin)
    assert not services.mfa_enrolment_required(admin)
    assert client.get("/api/v1/models/accounts.grant/").status_code == 200
    assert client.get("/accounts/no-such/").status_code == 404  # no longer redirected


# --- 2. TOTP at login: valid accepted, reused and expired rejected --------------------------


def test_valid_code_is_accepted_and_a_reused_code_is_not(admin):
    secret = enrol(login(admin))
    code = code_at(secret, 1)  # the activation code was step 0; this is the next period

    first, status = sign_in_with_code(admin, code, steps=1)
    assert status == 302
    assert logged_in(first)
    assert first.get("/api/v1/models/accounts.grant/").status_code == 200

    second, status = sign_in_with_code(admin, code, steps=1)  # same code again
    assert status == 200  # form re-rendered with an error
    assert not logged_in(second)
    assert second.get("/api/v1/models/accounts.grant/").status_code == 403


def test_an_expired_code_is_rejected(admin):
    secret = enrol(login(admin))
    client, status = sign_in_with_code(admin, code_at(secret, 1), steps=2)  # a period late
    assert status == 200
    assert not logged_in(client)
    client, status = sign_in_with_code(admin, code_at(secret, 3), steps=2)  # a period early
    assert status == 200
    assert not logged_in(client)
    client, status = sign_in_with_code(admin, code_at(secret, 2), steps=2)  # the current one
    assert (status, logged_in(client)) == (302, True)


def test_password_alone_is_not_a_login_once_totp_is_enrolled(admin):
    enrol(login(admin))
    client = WebClient()
    client.post("/accounts/login/", {"login": admin.username, "password": PASSWORD})
    assert not logged_in(client)
    assert client.get("/api/v1/models/accounts.grant/").status_code == 403


# --- 3. recovery codes work once ------------------------------------------------------------


def test_each_recovery_code_works_exactly_once(admin):
    enrol(login(admin))
    codes = Authenticator.objects.get(user=admin, type="recovery_codes").wrap().get_unused_codes()
    assert len(codes) == 10
    for code in codes[:3]:
        client, status = sign_in_with_code(admin, code)
        assert (status, logged_in(client)) == (302, True)
        assert services.is_administrator(admin)
        client, status = sign_in_with_code(admin, code)  # second use of the same code
        assert (status, logged_in(client)) == (200, False)
    remaining = Authenticator.objects.get(user=admin, type="recovery_codes").wrap()
    assert remaining.get_unused_codes() == codes[3:]


# --- 4. resetting MFA removes authority from an existing session -----------------------------


def test_existing_session_loses_admin_access_when_mfa_is_reset(admin):
    secret = enrol(login(admin))
    client, status = sign_in_with_code(admin, code_at(secret, 1), steps=1)
    assert status == 302
    assert client.get("/api/v1/models/accounts.grant/").status_code == 200

    Authenticator.objects.filter(user=admin).delete()  # the reset

    assert not services.is_administrator(admin)
    assert client.get("/api/v1/models/accounts.grant/").status_code == 403
    response = client.get("/accounts/password/change/")
    assert (response.status_code, response["Location"]) == (302, ACTIVATE)


# --- roles that need MFA are configurable ----------------------------------------------------


def test_roles_outside_the_setting_work_without_mfa_until_added_to_it():
    acme = Client.objects.create(name="Acme", slug="acme")
    require_mfa_for("administrator")
    dev = make_user("dev", "developer", acme)
    client = login(dev)
    assert client.get("/api/v1/roles").status_code == 200
    assert len(services.active_grants(dev)) == 1
    assert not services.mfa_enrolment_required(dev)

    require_mfa_for("administrator", "developer")
    assert client.get("/api/v1/roles").status_code == 403
    assert list(services.active_grants(dev)) == []
    assert client.get("/no/such/page")["Location"] == ACTIVATE

    add_totp(dev)
    assert client.get("/api/v1/roles").status_code == 200
    assert len(services.active_grants(dev)) == 1


def test_a_user_with_no_required_grant_is_never_sent_to_enrolment():
    require_mfa_for("administrator")  # with everyone, the default, a person with no role is asked
    plain = User.objects.create_user("plain", "plain@example.com", PASSWORD)
    client = login(plain)
    assert client.get("/accounts/no-such/").status_code == 404
    assert client.get("/api/v1/roles").status_code == 200


# --- no public sign-up -----------------------------------------------------------------------


def test_public_signup_is_closed():
    client = WebClient()
    page = client.get("/accounts/signup/")
    assert b"<form" not in page.content
    client.post(
        "/accounts/signup/",
        {
            "username": "intruder",
            "email": "i@example.com",
            "password1": PASSWORD,
            "password2": PASSWORD,
        },
    )
    assert not User.objects.filter(username="intruder").exists()


# --- emergency administrator -----------------------------------------------------------------


def test_database_allows_at_most_one_emergency_admin():
    User.objects.create_user("first", "a@example.com", PASSWORD, is_emergency_admin=True)
    User.objects.create_user("plain", "b@example.com", PASSWORD)  # False is unlimited
    User.objects.create_user("plain2", "c@example.com", PASSWORD)
    with pytest.raises(IntegrityError, match="one_emergency_admin"), transaction.atomic():
        User.objects.create_user("second", "d@example.com", PASSWORD, is_emergency_admin=True)
    assert User.objects.filter(is_emergency_admin=True).count() == 1


# --- hardening after review: encryption at rest, shared cache, audit -----------------------


def test_totp_secret_is_encrypted_at_rest(admin):
    secret = enrol(login(admin))
    stored = Authenticator.objects.get(user=admin, type=Authenticator.Type.TOTP).data["secret"]
    assert secret not in stored
    assert decrypt(stored) == secret


def test_replay_protection_uses_a_cache_shared_by_all_workers(settings):
    assert settings.CACHES["default"]["BACKEND"] == "django.core.cache.backends.db.DatabaseCache"


def test_mfa_enrolment_use_and_failure_are_audited(admin, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):  # the recovery codes' row
        secret = enrol(login(admin))
    sign_in_with_code(admin, code_at(secret, 1), steps=1)
    sign_in_with_code(admin, "000000", steps=2)
    events = AuditEvent.objects.filter(actor=admin).values_list("action", "outcome", "detail")
    assert ("mfa.added", "success", {"type": "totp"}) in events
    assert ("mfa.used", "success", {"type": "totp"}) in events
    assert ("mfa.failed", "failed", {"type": "totp"}) in events


def added(user: User) -> list[str]:
    rows = AuditEvent.objects.filter(actor=user, action="mfa.added")
    return sorted(row.detail["type"] for row in rows)


def test_two_step_is_added_together_with_its_audit_row(admin):
    """The row is part of the same transaction: no commit callback runs in this test."""
    enrol(login(admin))
    assert added(admin) == ["totp"]


def test_each_added_method_has_one_audit_row(admin, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        enrol(login(admin))
    assert added(admin) == ["recovery_codes", "totp"]


def test_new_recovery_codes_are_a_reset_not_an_added_method(
    admin, django_capture_on_commit_callbacks
):
    client = login(admin)
    with django_capture_on_commit_callbacks(execute=True):
        enrol(client)
        assert client.post("/accounts/2fa/recovery-codes/generate/").status_code == 302
    assert added(admin) == ["recovery_codes", "totp"]
    assert AuditEvent.objects.filter(actor=admin, action="mfa.reset").count() == 1


def test_two_step_is_not_added_when_its_audit_row_cannot_be_written(admin, monkeypatch):
    def refuse(actor, action, *args, **kwargs):
        if action == "mfa.added":
            raise RuntimeError("no audit")
        return record(actor, action, *args, **kwargs)

    client, record = login(admin), audit.record
    monkeypatch.setattr(audit, "record", refuse)
    with pytest.raises(RuntimeError, match="no audit"):
        enrol(client)
    assert not Authenticator.objects.filter(user=admin).exists()


def test_emergency_admin_login_is_audited(admin):
    User.objects.filter(pk=admin.pk).update(is_emergency_admin=True)
    login(admin)
    assert AuditEvent.objects.filter(actor=admin, action="emergency_admin.login").exists()
