"""M06-0 (a), decision 0170, AR50: scheduled work runs as one system actor, not as the oldest
administrator. The actor is one record a data file makes, with a fixed external ID; it has no
password and no sign-in, shows as "System", and the audit rows of scheduled work name it."""

import ast
from datetime import timedelta
from pathlib import Path

import pytest
from django.contrib.auth import authenticate
from django.core.management import call_command
from django.utils import timezone

from base.accounts import services
from base.accounts.authority import AuthorityContext
from base.accounts.models import ExternalId, User
from base.accounts.services import system_actor
from base.audit.models import AuditEvent, ServerError
from base.tests.invitations_grants_helpers import make_user

pytestmark = pytest.mark.django_db
PLATFORM = Path(__file__).parents[2]


def test_the_system_actor_is_one_record_with_a_fixed_external_id():
    actor = system_actor()
    ident = ExternalId.objects.get(module="base", name="accounts_user_system")
    assert (ident.model, ident.res_id) == ("accounts.User", str(actor.pk))
    assert User.objects.filter(username="shiso-system").count() == 1
    assert actor.get_full_name() == "System"


def test_the_system_actor_has_no_password_and_cannot_sign_in():
    actor = system_actor()
    assert not actor.has_usable_password()
    assert authenticate(username=actor.username, password="") is None
    assert authenticate(username=actor.username, password="!") is None
    assert not actor.is_staff and not actor.is_superuser and not actor.is_service_account


def test_the_system_actor_is_hidden_from_people_and_the_administrator_count():
    assert system_actor().is_archived
    assert not services.is_system_actor(make_user("someone"))
    assert not services.administrator_exists()
    assert not services.is_administrator(system_actor())


def test_the_system_actor_may_discover_hosts_without_any_grant():
    context = AuthorityContext.for_user(system_actor())
    assert context.is_administrator and context.holds("discover_hosts", "all")


def test_no_code_picks_the_oldest_administrator():
    """The old rule was an ordered query of administrator grants; nothing may bring it back."""
    offenders = []
    for path in sorted(PLATFORM.glob("*/**/*.py")):
        if "/tests/" in path.as_posix() or "/migrations/" in path.as_posix():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "order_by" and "grants__role__key" in ast.unparse(
                    node.func.value
                ):
                    offenders.append(f"{path.relative_to(PLATFORM)}:{node.lineno}")
    assert offenders == []


def test_the_prune_jobs_name_the_system_actor_in_the_audit():
    from base.audit.retention import prune_server_errors

    old = ServerError.objects.create(
        error_id="old", method="GET", path="/api/v1/x", version="1",
        exception_type="builtins.X", message="m", traceback="tb",
    )  # fmt: skip
    ServerError.objects.filter(pk=old.pk).update(occurred_at=timezone.now() - timedelta(days=40))
    assert prune_server_errors(30) == 1
    event = AuditEvent.objects.get(action="retention.server_errors_pruned")
    assert event.actor == system_actor()


def test_the_idempotency_prune_command_exists_and_runs():
    call_command("prune", "prune_idempotency_keys")
