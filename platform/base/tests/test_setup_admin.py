"""P04: first administrator setup (command, token model and /setup view) against real PostgreSQL."""

import hashlib
import re
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from base.accounts import services
from base.accounts.models import AccountToken, Grant, Role, User

from .setup_admin_helpers import GOOD_PASSWORD

pytestmark = pytest.mark.django_db


def run_setup(username: str = "root") -> str:
    out = StringIO()
    call_command("setup_admin", username=username, email=f"{username}@example.com", stdout=out)
    return out.getvalue()


def raw_token(output: str) -> str:
    match = re.search(r"^http://localhost:8000/setup/(\S+)$", output, re.MULTILINE)
    assert match, output
    return match.group(1)


def snapshot() -> tuple[list[tuple[object, ...]], ...]:
    return tuple(
        list(model.objects.order_by("pk").values_list()) for model in (User, AccountToken, Grant)
    )


def post_password(client: Client, token: str, password: str = GOOD_PASSWORD):
    return client.post(f"/setup/{token}", {"new_password1": password, "new_password2": password})


def test_first_run_creates_pending_admin_and_stores_only_the_hash():
    output = run_setup()
    raw = raw_token(output)

    admin = User.objects.get(username="root")
    assert (admin.is_active, admin.is_staff, admin.is_superuser) == (False, True, True)
    assert admin.is_emergency_admin
    assert not admin.has_usable_password()

    grant = Grant.objects.get(user=admin)  # inert until the user is active
    assert (grant.role.key, grant.client, grant.project, grant.environment) == (
        "administrator",
        None,
        None,
        None,
    )
    assert not services.is_administrator(admin)

    token = AccountToken.objects.get(user=admin)
    assert token.token_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert token.used_at is None
    assert timedelta(minutes=29) < token.expires_at - token.created_at <= timedelta(minutes=30)

    stored = [str(v) for row in snapshot() for values in row for v in values]
    assert raw not in "\n".join(stored)
    assert output.count("/setup/") == 1


def test_second_run_refuses_and_changes_nothing_while_a_link_is_outstanding():
    run_setup()
    before = snapshot()
    with pytest.raises(CommandError, match="outstanding"):
        run_setup("other")
    assert snapshot() == before


def test_second_run_refuses_and_changes_nothing_when_an_admin_exists():
    User.objects.create_superuser("existing", "e@example.com", GOOD_PASSWORD)
    before = snapshot()
    with pytest.raises(CommandError, match="administrator already exists"):
        run_setup()
    assert snapshot() == before


def test_run_after_expiry_replaces_the_abandoned_pending_admin():
    run_setup()
    AccountToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    new_raw = raw_token(run_setup())  # same username is free again
    assert User.objects.exclude(pk=services.system_actor().pk).count() == 1  # not the system actor
    assert AccountToken.objects.count() == 1
    assert Client().get(f"/setup/{new_raw}").status_code == 200


def test_unknown_expired_and_used_tokens_are_404():
    raw = raw_token(run_setup())
    client = Client()
    assert client.get("/setup/not-a-real-token").status_code == 404

    AccountToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert client.get(f"/setup/{raw}").status_code == 404
    assert post_password(client, raw).status_code == 404

    AccountToken.objects.update(
        expires_at=timezone.now() + timedelta(minutes=5), used_at=timezone.now()
    )
    response = client.get(f"/setup/{raw}")
    assert response.status_code == 404
    assert raw.encode() not in response.content


def test_weak_password_is_rejected_and_nothing_changes():
    raw = raw_token(run_setup())
    response = post_password(Client(), raw, "password")
    assert response.status_code == 200
    assert b"too common" in response.content or b"too short" in response.content
    assert not User.objects.get(username="root").is_active
    assert AccountToken.objects.get().used_at is None


def test_valid_token_sets_password_activates_user_and_is_single_use():
    raw = raw_token(run_setup())
    client = Client(enforce_csrf_checks=True)

    form = client.get(f"/setup/{raw}")
    assert form.status_code == 200
    csrf = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', form.content.decode())
    assert csrf
    data = {
        "csrfmiddlewaretoken": csrf.group(1),
        "new_password1": GOOD_PASSWORD,
        "new_password2": GOOD_PASSWORD,
    }
    response = client.post(f"/setup/{raw}", data)
    assert response.status_code == 302
    assert response["Location"] == reverse("account-ready")

    admin = User.objects.get(username="root")
    assert admin.is_active
    assert admin.check_password(GOOD_PASSWORD)
    assert AccountToken.objects.get().used_at is not None
    assert not services.is_administrator(admin)  # the grant stays inert until TOTP is enrolled
    assert services.mfa_enrolment_required(admin)

    # Double submit with the same (still valid) CSRF token: the token is spent.
    assert client.post(f"/setup/{raw}", data).status_code == 404


def test_post_without_csrf_token_is_forbidden():
    raw = raw_token(run_setup())
    response = post_password(Client(enforce_csrf_checks=True), raw)
    assert response.status_code == 403
    assert not User.objects.get(username="root").is_active
    assert AccountToken.objects.get().used_at is None


def test_a_grant_based_administrator_blocks_a_second_setup():
    user = User.objects.create_user("granted", "g@example.com", GOOD_PASSWORD)  # not a superuser
    Grant.objects.create(user=user, role=Role.objects.get(key="administrator"))
    before = snapshot()
    with pytest.raises(CommandError, match="administrator already exists"):
        run_setup()
    assert snapshot() == before


def test_an_outstanding_invitation_does_not_block_setup():
    invitee = User.objects.create_user("invitee", "i@example.com", is_active=False)
    AccountToken.objects.create(user=invitee, token_hash="0" * 64, purpose="invite")
    raw_token(run_setup())
    assert AccountToken.objects.filter(purpose="setup").count() == 1
    assert User.objects.filter(username="invitee").exists()
