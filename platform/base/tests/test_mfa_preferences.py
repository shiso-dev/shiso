"""Two-step sign-in in Preferences: what the section reads, and what allauth's own pages must
keep doing behind it (a required role cannot turn two-step off, recovery codes ask for the
password again, each page leads back to Preferences)."""

from datetime import timedelta

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from django.test import Client as WebClient
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts.models import TrustedBrowser, User

from .invitations_grants_helpers import require_mfa_for
from .mfa_flow_helpers import login, make_user
from .mfa_helpers import add_totp, code_at
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD
from .test_mfa import enrol, open_activation, sign_in_with_code

pytestmark = pytest.mark.django_db

LIST = "/api/v1/session/trusted-browsers"
DEACTIVATE = "/accounts/2fa/totp/deactivate/"
RECOVERY_CODES = "/accounts/2fa/recovery-codes/"
PREFERENCES = "/preferences"
BACK = "/preferences#tab=security"


def totp_count(user) -> int:
    return int(Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).count())


@pytest.mark.parametrize(
    ("role", "enrolled", "required_roles", "on", "required"),
    [
        ("administrator", True, ["administrator"], True, True),
        ("developer", False, ["administrator"], False, False),
        ("developer", True, ["administrator"], True, False),
        ("developer", True, ["administrator", "developer"], True, True),
    ],
)
def test_the_section_is_told_whether_two_step_is_on_and_required(
    role, enrolled, required_roles, on, required
):
    require_mfa_for(*required_roles)
    user = make_user("person", role)
    if enrolled:
        add_totp(user)
    api = APIClient()
    api.force_login(user)
    body = api.get(LIST).json()
    assert (body.get("two_step_on"), body.get("two_step_required")) == (on, required), body


@pytest.mark.parametrize("role", ["administrator", "developer"])
def test_the_server_refuses_to_turn_off_two_step_for_a_required_role(role):
    require_mfa_for("administrator", "developer")
    user = make_user("person", role)
    client = login(user)
    enrol(client)  # leaves the session freshly reauthenticated
    client.post(DEACTIVATE)
    assert totp_count(user) == 1


def test_a_role_that_does_not_require_two_step_can_turn_it_off_and_lands_on_preferences():
    require_mfa_for("administrator")
    dev = make_user("dev", "developer")
    client = login(dev)
    enrol(client)
    response = client.post(f"{DEACTIVATE}?next={PREFERENCES}", {"next": PREFERENCES})
    assert totp_count(dev) == 0
    assert (response.status_code, response["Location"]) == (302, PREFERENCES)


def test_turning_it_off_never_redirects_to_another_site():
    require_mfa_for("administrator")
    dev = make_user("dev", "developer")
    client = login(dev)
    enrol(client)
    evil = "https://evil.example/"
    response = client.post(f"{DEACTIVATE}?next={evil}", {"next": evil})
    assert response.status_code == 302
    assert "evil.example" not in response["Location"]


def test_recovery_codes_ask_for_reauthentication_before_they_show():
    admin = make_user("boss", "administrator")
    secret = enrol(login(admin))
    fresh, status = sign_in_with_code(admin, code_at(secret, 1), steps=1)
    assert status == 302
    response = fresh.get(RECOVERY_CODES)
    assert response.status_code == 302
    assert "reauthenticate" in response["Location"]


@pytest.mark.parametrize(
    "path",
    [RECOVERY_CODES, RECOVERY_CODES + "generate/", DEACTIVATE],
)
def test_the_way_back_to_preferences_is_on_the_page(path):
    require_mfa_for("administrator")
    client = login(make_user("dev", "developer"))
    enrol(client)
    response = client.get(path)
    assert response.status_code == 200
    assert f'href="{BACK}"' in response.content.decode()


def test_the_way_back_to_preferences_is_on_the_set_up_page():
    require_mfa_for("administrator")
    response = open_activation(login(make_user("dev", "developer")))
    assert response.status_code == 200
    assert f'href="{BACK}"' in response.content.decode()


def trusted_row(user: User, label: str) -> TrustedBrowser:
    return TrustedBrowser.objects.create(
        user=user,
        token_hash=f"hash-{user.username}-{label}".ljust(64, "0"),
        label=label,
        expires_at=timezone.now() + timedelta(days=30),
    )


def test_the_server_refuses_a_required_role_even_when_it_posts_straight_to_the_address():
    """Hiding the link is not the rule: a fresh, reauthenticated session cannot turn it off."""
    require_mfa_for("administrator")
    admin = make_user("boss", "administrator")
    client = login(admin)
    enrol(client)
    client.post(DEACTIVATE, {"next": PREFERENCES})
    assert totp_count(admin) == 1


def test_a_required_role_is_not_offered_the_turn_off_page_either():
    require_mfa_for("administrator")
    client = login(make_user("boss", "administrator"))
    enrol(client)
    response = client.get(DEACTIVATE)
    assert (
        response.status_code != 200 or "Turn off two-step sign-in" not in response.content.decode()
    )


def test_the_same_person_loses_the_right_when_the_role_is_added_to_the_setting():
    """Not a one-time check at enrolment: the setting is read when turning off."""
    require_mfa_for("administrator")
    dev = make_user("dev", "developer")
    client = login(dev)
    enrol(client)
    require_mfa_for("administrator", "developer")
    client.post(DEACTIVATE, {"next": PREFERENCES})
    assert totp_count(dev) == 1


def test_a_signed_out_person_gets_no_two_step_facts_and_cannot_turn_it_off():
    require_mfa_for("administrator")
    dev = make_user("dev", "developer")
    add_totp(dev)
    anyone = APIClient()
    listing = anyone.get(LIST)
    assert listing.status_code == 403
    assert "two_step" not in listing.content.decode()
    web = WebClient()
    for path in ("/accounts/2fa/", RECOVERY_CODES, DEACTIVATE):
        response = web.get(path)
        assert response.status_code == 302, path
        assert "/accounts/login/" in response["Location"], path
    web.post(DEACTIVATE)
    assert totp_count(dev) == 1


def test_recovery_codes_are_not_in_the_page_before_the_password_and_not_after_a_wrong_one():
    admin = make_user("boss", "administrator")
    secret = enrol(login(admin))
    codes = Authenticator.objects.get(user=admin, type=Authenticator.Type.RECOVERY_CODES)
    unused = RecoveryCodes(codes).get_unused_codes()
    assert unused
    fresh, status = sign_in_with_code(admin, code_at(secret, 1), steps=1)
    assert status == 302
    before = fresh.get(RECOVERY_CODES)
    assert before.status_code == 302
    reauth = before["Location"]
    wrong = fresh.post(reauth, {"password": "not-the-password"})
    assert wrong.status_code == 200
    assert not any(code in wrong.content.decode() for code in unused)
    again = fresh.get(RECOVERY_CODES)
    assert again.status_code == 302
    assert "reauthenticate" in again["Location"]
    assert not any(code in again.content.decode() for code in unused)


def test_after_the_password_the_recovery_codes_show():
    admin = make_user("boss", "administrator")
    secret = enrol(login(admin))
    codes = Authenticator.objects.get(user=admin, type=Authenticator.Type.RECOVERY_CODES)
    unused = RecoveryCodes(codes).get_unused_codes()
    fresh, _ = sign_in_with_code(admin, code_at(secret, 1), steps=1)
    reauth = fresh.get(RECOVERY_CODES)["Location"]
    assert fresh.post(reauth, {"password": PASSWORD}).status_code == 302
    page = fresh.get(RECOVERY_CODES)
    assert page.status_code == 200
    assert unused[0] in page.content.decode()


def test_one_person_cannot_forget_anothers_trusted_browser_by_any_address():
    require_mfa_for("administrator")
    mine = make_user("mine", "developer")
    theirs = make_user("theirs", "developer")
    row = trusted_row(theirs, "Chrome on Windows")
    api = APIClient()
    api.force_login(mine)
    assert api.delete(f"{LIST}/{row.pk}").status_code == 404
    web = login(mine)
    assert web.post(f"/accounts/2fa/forget-trusted/{row.pk}").status_code == 404
    assert TrustedBrowser.objects.filter(pk=row.pk).exists()


def test_forget_all_forgets_only_the_signed_in_persons_browsers():
    require_mfa_for("administrator")
    mine = make_user("mine", "developer")
    theirs = make_user("theirs", "developer")
    trusted_row(mine, "Chrome on Windows")
    trusted_row(mine, "Safari on iPhone")
    kept = trusted_row(theirs, "Firefox on Linux")
    api = APIClient()
    api.force_login(mine)
    assert api.post("/api/v1/session/forget-trusted-browsers").status_code == 204
    assert not TrustedBrowser.objects.filter(user=mine).exists()
    assert list(TrustedBrowser.objects.filter(user=theirs)) == [kept]
    theirs.refresh_from_db()
    assert theirs.mfa_trust_epoch == 0


def test_the_list_holds_only_the_signed_in_persons_browsers_beside_the_new_facts():
    require_mfa_for("administrator")
    mine = make_user("mine", "developer")
    theirs = make_user("theirs", "developer")
    trusted_row(mine, "Chrome on Windows")
    trusted_row(theirs, "Firefox on Linux")
    api = APIClient()
    api.force_login(mine)
    body = api.get(LIST).json()
    assert [row["label"] for row in body["browsers"]] == ["Chrome on Windows"]
    assert {"days", "browsers", "two_step_on", "two_step_required"} <= set(body)
