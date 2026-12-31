"""TS2 after the security review: setting up two-step ends the person's other sessions, also a
sign-in accepted at the same instant."""

import threading
from unittest.mock import patch

import pytest
from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.stages import LoginStageController
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.forms import ActivateTOTPForm
from allauth.usersessions.models import UserSession
from django.db import connection
from django.test import Client as WebClient

from base.accounts import services
from base.accounts.models import TrustedBrowser
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.mfa_flow_helpers import ACTIVATE, AUTHENTICATE, logged_in, login, make_user
from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.operations_helpers import env_target
from base.tests.setup_admin_helpers import GOOD_PASSWORD as PASSWORD
from fleet.operations.models import Approval
from fleet.tests.operations_helpers import create

ME = "/api/v1/roles"


def enrol(client: WebClient):
    page = client.get(ACTIVATE)
    if page.status_code == 302:  # the password again first
        client.post(page["Location"], {"password": PASSWORD})
        client.get(ACTIVATE)
    with clock():
        return client.post(ACTIVATE, {"code": code_at(client.session["mfa.totp.secret"])})


def assert_ended(client: WebClient) -> None:
    answer = client.get(ME)
    assert answer.status_code in (401, 403), answer.content
    assert answer.json().get("code") != "two_step_required"


def approve(client: WebClient, op):
    return client.post(
        f"/api/v1/models/operations.operation/{op.pk}/actions/approve",
        {"plan_revision": 1, "code": "00000000"},
        content_type="application/json",
        HTTP_IDEMPOTENCY_KEY="ts2",
    )


@pytest.mark.django_db
@pytest.mark.parametrize("first", ["owner", "thief"])
def test_m1_setting_up_ends_every_other_session(world, django_capture_on_commit_callbacks, first):
    admin = make_admin("victim")
    op = create(admin, [env_target(world.envs["A1-prod"])], "k")
    Authenticator.objects.filter(user=admin).delete()  # open sessions from before the upgrade
    sessions = {"thief": login(admin), "owner": login(admin)}
    setter = sessions.pop(first)
    ((_, other),) = sessions.items()
    TrustedBrowser.objects.create(
        user=admin, token_hash="x", label="Old", expires_at="2099-01-01T00:00:00Z"
    )
    with django_capture_on_commit_callbacks(execute=False):  # all inside the one transaction
        assert enrol(setter).status_code == 302
    assert not TrustedBrowser.objects.filter(user=admin).exists()
    assert setter.get(ME).status_code == 200  # goes on without a new sign-in
    assert list(UserSession.objects.filter(user=admin).values_list("session_key", flat=True)) == [
        setter.session.session_key
    ]
    assert_ended(other)
    assert approve(other, op).status_code in (401, 403)
    assert Approval.objects.count() == 0
    again = login(admin)  # the password alone now stops at the code
    assert not logged_in(again)


@pytest.mark.django_db
def test_m1_the_app_is_not_added_if_ending_fails():
    ensure_roles()
    user = make_user("p", "developer")
    client = login(user)
    with patch.object(services, "end_sessions", side_effect=RuntimeError("no")):
        with pytest.raises(RuntimeError):
            enrol(client)
    assert not Authenticator.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_a_second_click_on_activate_shows_the_recovery_codes():
    ensure_roles()
    user = make_user("p", "developer")
    client = login(user)
    read = ActivateTOTPForm.clean_code

    def the_first_click_lands_meanwhile(form):
        code = read(form)
        add_totp(user)
        return code

    with patch.object(ActivateTOTPForm, "clean_code", the_first_click_lands_meanwhile):
        answer = enrol(client)
    assert (answer.status_code, answer["Location"]) == (
        302,
        "/accounts/2fa/recovery-codes/?next=%2F",
    )
    assert Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("how", ["replaced", "reset"])
def test_m1_also_when_the_app_is_replaced_or_added_after_a_reset(how):
    ensure_roles()
    user = make_user("p", "developer")
    one, two = login(user), login(user)  # no app yet, so both get in
    add_totp(user)
    if how == "replaced":
        Authenticator.objects.filter(user=user).delete()
    else:
        services.reset_sign_in(make_admin("boss"), user)
        user.set_password(PASSWORD)
        user.save()
        one, two = login(user), login(user)
    assert enrol(one).status_code == 302
    assert one.get(ME).status_code == 200
    assert_ended(two)


@pytest.mark.django_db
def test_a_set_up_that_lands_after_the_code_check_refuses_the_sign_in():
    ensure_roles()
    user = make_user("p", "developer")
    handle = LoginStageController.handle

    def then_set_up(controller):
        response = handle(controller)
        add_totp(user)
        return response

    client = WebClient()
    with patch.object(LoginStageController, "handle", then_set_up):
        answer = client.post("/accounts/login/", {"login": "p", "password": PASSWORD})
    assert (answer.status_code, answer["Location"]) == (302, "/accounts/login/")
    assert not logged_in(client)
    assert login(user).get(AUTHENTICATE).status_code == 200


@pytest.mark.django_db(transaction=True)
def test_a_set_up_waits_for_a_sign_in_that_is_being_accepted():
    ensure_roles()
    user = make_user("p", "developer")
    owner, thief = login(user), WebClient()
    inside, release = threading.Event(), threading.Event()
    accept = DefaultAccountAdapter.login

    def slow(adapter, request, person):
        accept(adapter, request, person)
        inside.set()
        release.wait(20)

    def run(work) -> threading.Thread:
        def target() -> None:
            try:
                work()
            finally:
                connection.close()

        thread = threading.Thread(target=target)
        thread.start()
        return thread

    with patch.object(DefaultAccountAdapter, "login", slow):
        signing_in = run(
            lambda: thief.post("/accounts/login/", {"login": "p", "password": PASSWORD})
        )
        assert inside.wait(20)
        setting_up = run(lambda: enrol(owner))
        setting_up.join(3)
        waited = setting_up.is_alive()
        release.set()
        signing_in.join(30)
        setting_up.join(30)
    assert waited
    assert Authenticator.objects.filter(user=user, type="totp").exists()
    assert_ended(thief)
    assert owner.get(ME).status_code == 200
