"""Decision 37 (owner, 23 Dec): no self-service email page, and an unconfirmed address does not
block two-step set-up. Also: the pages that show secrets are never cached, and turning two-step
off is one transaction with its audit rows."""

import pytest
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from django.test import Client as WebClient

from base.accounts.models import TrustedBrowser
from base.audit.models import AuditEvent

from .invitations_grants_helpers import require_mfa_for
from .mfa_flow_helpers import ACTIVATE, login, make_user
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD
from .test_mfa import enrol
from .test_two_step_page_without_list import trusted

pytestmark = pytest.mark.django_db
DEACTIVATE = "/accounts/2fa/totp/deactivate/"
CODES = "/accounts/2fa/recovery-codes/"
EMAIL = "/accounts/email/"


def person(username: str = "dev"):
    require_mfa_for("administrator")
    return make_user(username, "developer")


@pytest.mark.parametrize(
    "path",
    [EMAIL, "/accounts/confirm-email/", "/accounts/confirm-email/no-such-key/"],
)
def test_the_email_pages_are_gone(path):
    for client in (login(person()), WebClient()):
        assert client.get(path).status_code == 404
        assert client.post(path, {"email": "a@example.com", "action_add": ""}).status_code == 404
    assert not EmailAddress.objects.filter(email="a@example.com").exists()


def test_no_reachable_page_fails_or_leads_to_the_email_page():
    signed_in = login(person())
    enrol(signed_in)
    pending = login(make_user("boss", "administrator"))  # must still set up two-step
    paths = [
        "/accounts/",
        "/accounts/login/",
        "/accounts/logout/",
        "/accounts/signup/",
        "/accounts/inactive/",
        "/accounts/reauthenticate/",
        "/accounts/password/change/",
        "/accounts/password/set/",
        "/accounts/2fa/",
        "/accounts/2fa/authenticate/",
        "/accounts/2fa/reauthenticate/",
        ACTIVATE,
        DEACTIVATE,
        CODES,
        CODES + "generate/",
    ]
    for client in (signed_in, pending, WebClient()):
        for path in paths:
            page = client.get(path, follow=True)
            assert page.status_code != 500, path  # 503: the app shell, where web is not built
            assert EMAIL not in [url for url, _ in page.redirect_chain], path
            assert EMAIL not in page.content.decode(), path


def test_an_unconfirmed_address_does_not_block_two_step_set_up():
    require_mfa_for("administrator")
    boss = make_user("boss", "administrator")
    EmailAddress.objects.create(user=boss, email="new@example.com", verified=False)
    client = login(boss)
    enrol(client)
    assert Authenticator.objects.filter(user=boss, type=Authenticator.Type.TOTP).exists()
    assert client.get("/preferences").status_code != 302


@pytest.mark.parametrize("path", [CODES, CODES + "generate/", ACTIVATE])
def test_pages_that_show_secrets_are_never_cached(path):
    client = login(person())
    if path == ACTIVATE:  # set-up answers only before two-step is on
        client.post("/accounts/reauthenticate/", {"password": PASSWORD})
    else:
        enrol(client)
    page = client.get(path)
    assert page.status_code == 200
    assert "no-store" in page.get("Cache-Control", "")


def test_two_step_stays_on_when_its_audit_row_cannot_be_written(monkeypatch):
    dev = person()
    client = login(dev)
    enrol(client)

    def refuse(*args, **kwargs):
        raise RuntimeError("audit refused")

    monkeypatch.setattr("base.audit.services.record", refuse)
    with pytest.raises(RuntimeError):
        client.post(DEACTIVATE)
    assert Authenticator.objects.filter(user=dev, type=Authenticator.Type.TOTP).exists()


def test_turning_it_off_audits_the_person_and_forgets_their_browsers():
    dev = person()
    other = make_user("other", "developer")
    client = login(dev)
    enrol(client)
    trusted(dev, "Chrome on Windows")
    kept = trusted(other, "Firefox on Linux")
    assert client.post(DEACTIVATE).status_code == 302
    rows = AuditEvent.objects.filter(action="mfa.removed")
    assert sorted((r.actor_id, r.target_type, r.target_id, r.detail["type"]) for r in rows) == [
        (dev.pk, "accounts.user", str(dev.pk), "recovery_codes"),
        (dev.pk, "accounts.user", str(dev.pk), "totp"),
    ]
    assert list(TrustedBrowser.objects.all()) == [kept]


def test_turning_it_off_leaves_no_message_for_a_later_page():
    client = login(person())
    enrol(client)
    client.post(DEACTIVATE)
    later = client.get("/accounts/password/change/")
    assert later.status_code == 200
    assert "deactivated" not in later.content.decode().lower()
