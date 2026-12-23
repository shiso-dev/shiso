"""P-RET, decision 0178 point 2 and R4/MW-09: one nightly prune, one 30-day rule, over every model
that can expire, be used or be revoked; and one shared helper behind every prune command.

A row is deleted 30 days after it stops being usable: its `expires_at`, `used_at` or `revoked_at`
(never `last_used_at`). Allauth's `EmailConfirmation` has none of those fields, so it stops being
usable at `sent` plus the confirmation lifetime. Trusted browsers get the same 30 days."""

import uuid
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from allauth.account import app_settings as allauth_settings
from allauth.account.models import EmailAddress, EmailConfirmation
from django.apps import apps
from django.core.management import call_command, get_commands, load_command_class
from django.core.management.base import CommandError
from django.db.models import QuerySet
from django.utils import timezone

from base import scheduling
from base.accounts.models import AccountToken, ApiToken, TrustedBrowser
from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.tests.authority_helpers import make_user
from fleet.agents.models import EnrollmentToken
from fleet.tests.agents_helpers import make_agent
from monitoring.models import LogRequest

COMMAND = "prune_expired_rows"
GRACE = 30  # days after a row stops being usable (0178 point 2)
PLATFORM = Path(__file__).resolve().parents[1]


def ago(days: float) -> Any:
    return timezone.now() - timedelta(days=days)


def user() -> Any:
    return make_user(f"t{uuid.uuid4().hex[:8]}")


def account_token(**fields: Any) -> QuerySet[Any]:
    fields.setdefault("expires_at", ago(-5))
    row = AccountToken.objects.create(token_hash=uuid.uuid4().hex, user=user(), **fields)
    return AccountToken.objects.filter(pk=row.pk)


def api_token(**fields: Any) -> QuerySet[Any]:
    fields.setdefault("expires_at", ago(-5))
    who = user()
    row = ApiToken.objects.create(
        service_account=who, created_by=who, prefix=uuid.uuid4().hex[:8],
        token_hash=uuid.uuid4().hex, **fields,
    )  # fmt: skip
    return ApiToken.objects.filter(pk=row.pk)


def enrollment_token(**fields: Any) -> QuerySet[Any]:
    fields.setdefault("expires_at", ago(-5))
    agent = make_agent()[0]
    if "used_at" in fields:  # used iff an agent (a database constraint)
        fields["agent"] = agent
    row = EnrollmentToken.objects.create(
        host=agent.host, token_hash=uuid.uuid4().hex, created_by=user(), **fields
    )
    return EnrollmentToken.objects.filter(pk=row.pk)


def trusted_browser(**fields: Any) -> QuerySet[Any]:
    fields.setdefault("expires_at", ago(-5))
    row = TrustedBrowser.objects.create(
        user=user(), token_hash=uuid.uuid4().hex, label="b", **fields
    )
    return TrustedBrowser.objects.filter(pk=row.pk)


def log_request(**fields: Any) -> QuerySet[Any]:
    fields.setdefault("expires_at", ago(-5))
    row = LogRequest.objects.create(
        request_id=uuid.uuid4().hex[:16], agent=make_agent()[0], params={}, **fields
    )
    return LogRequest.objects.filter(pk=row.pk)


def email_confirmation(sent: Any) -> QuerySet[Any]:
    who = user()
    address = EmailAddress.objects.create(user=who, email=f"{who.username}@example.com")
    row = EmailConfirmation.objects.create(
        email_address=address, key=uuid.uuid4().hex, created=sent, sent=sent
    )
    rows: QuerySet[Any] = EmailConfirmation.objects.filter(pk=row.pk)
    return rows


CONFIRMATION_DAYS = allauth_settings.EMAIL_CONFIRMATION_EXPIRE_DAYS

# name -> a row that stopped being usable `days` ago (a negative number: it still is usable)
STOPPED: dict[str, Callable[[float], QuerySet[Any]]] = {
    "account-token-expired": lambda d: account_token(expires_at=ago(d)),
    "account-token-used": lambda d: account_token(used_at=ago(d)),
    "api-token-expired": lambda d: api_token(expires_at=ago(d)),
    "api-token-revoked": lambda d: api_token(revoked_at=ago(d)),
    "enrollment-token-expired": lambda d: enrollment_token(expires_at=ago(d)),
    "enrollment-token-used": lambda d: enrollment_token(used_at=ago(d)),
    "trusted-browser-expired": lambda d: trusted_browser(expires_at=ago(d)),
    "email-confirmation-sent": lambda d: email_confirmation(ago(d + CONFIRMATION_DAYS)),
    "log-request-expired": lambda d: log_request(expires_at=ago(d)),
}
KINDS = sorted(STOPPED)


@pytest.mark.django_db
@pytest.mark.parametrize("kind", KINDS)
def test_a_row_goes_thirty_days_after_it_stops_being_usable_and_not_before(kind):
    old, inside = STOPPED[kind](GRACE + 1), STOPPED[kind](GRACE - 1)

    call_command(COMMAND)

    assert not old.exists(), f"{kind}: stopped {GRACE + 1} days ago and still here"
    assert inside.exists(), f"{kind}: stopped {GRACE - 1} days ago and already deleted"


@pytest.mark.django_db
@pytest.mark.parametrize("kind", [k for k in KINDS if k.endswith("expired")])
def test_a_row_that_has_not_yet_expired_is_never_pruned(kind):
    live = STOPPED[kind](-2)
    call_command(COMMAND)
    assert live.exists()


@pytest.mark.django_db
def test_a_last_used_date_is_not_a_used_date():
    """`last_used_at` says when it was last seen, not that it stopped working."""
    api = api_token(last_used_at=ago(400))
    browser = trusted_browser(last_used_at=ago(400))
    call_command(COMMAND)
    assert api.exists() and browser.exists()


@pytest.mark.django_db
def test_an_unused_expired_enrolment_token_is_pruned_like_any_other():
    """It was exempt as 'one row per enrolled host'; unused expired ones are not per host."""
    gone = enrollment_token(expires_at=ago(GRACE + 5))
    call_command(COMMAND)
    assert not gone.exists()


@pytest.mark.django_db
def test_dry_run_deletes_nothing_and_writes_nothing():
    rows = [STOPPED[kind](GRACE + 1) for kind in KINDS]
    call_command(COMMAND, "--dry-run")
    assert all(r.exists() for r in rows)
    assert not AuditEvent.objects.filter(action__startswith="retention.").exists()


@pytest.mark.django_db
def test_one_run_over_every_model_writes_one_system_actor_row():
    rows = [STOPPED[kind](GRACE + 1) for kind in KINDS]
    call_command(COMMAND)
    assert not any(r.exists() for r in rows)
    event = AuditEvent.objects.get(action__startswith="retention.")
    assert event.actor == system_actor()


@pytest.mark.django_db
def test_a_run_deletes_in_batches():
    rows = [account_token(expires_at=ago(GRACE + 1)) for _ in range(3)]
    call_command(COMMAND, "--batch-size", "1")
    assert not any(r.exists() for r in rows)


@pytest.mark.django_db
def test_the_three_commands_it_replaces_are_gone():
    for old in ("prune_account_tokens", "prune_api_tokens", "prune_trusted_browsers"):
        assert old not in get_commands()
        with pytest.raises(CommandError):
            call_command(old)


def test_it_is_scheduled_once_by_base_and_the_old_jobs_are_not():
    jobs = {j.command: j for j in scheduling.prune_jobs()}
    assert COMMAND in jobs and jobs[COMMAND].owner_module == "base"
    assert jobs[COMMAND].every <= timedelta(days=1)
    assert not {"prune_account_tokens", "prune_api_tokens", "prune_trusted_browsers"} & set(jobs)


def test_base_does_not_name_fleet_models():
    """FL-04/D11: a lower module never names a higher one. The enrolment token reaches the prune
    by declaring itself, not by base importing or naming it."""
    base = PLATFORM / "base"
    named = [
        str(p.relative_to(PLATFORM))
        for p in base.rglob("*.py")
        if "tests" not in p.parts
        and "migrations" not in p.parts
        and any(n in p.read_text("utf-8") for n in ("EnrollmentToken", "agents_enrollmenttoken"))
    ]
    assert named == []


# Every model with an expiry, use or revoke state is pruned by `prune_expired_rows`, or is one of
# the few that are pruned with their parent or are themselves the record. A new one is in neither
# list, so this fails until its author says which (and adds a row to STOPPED above).
PRUNED_HERE = {
    "accounts_accounttoken", "accounts_apitoken", "accounts_trustedbrowser",
    "agents_enrollmenttoken", "monitoring_logrequest",
}  # fmt: skip
PRUNED_WITH_THEIR_OPERATION = {
    "agents_agenttask", "operations_approval", "operations_resourcelease",
}  # fmt: skip
KEPT_AS_THE_RECORD = {
    "accounts_grant": "an expired grant stays as the record of who could do what",
    "agents_agent": "the revoked agent is the record of that host's agent",
    "agents_host": "the revoked host is the record of that host",
}


def test_every_model_with_an_expiry_use_or_revoke_state_is_pruned_or_a_record():
    states = {"expires_at", "used_at", "revoked_at"}
    with_state = {
        m._meta.db_table for m in apps.get_models() if states & {f.name for f in m._meta.fields}
    }
    unsorted = with_state - PRUNED_HERE - PRUNED_WITH_THEIR_OPERATION - set(KEPT_AS_THE_RECORD)
    assert unsorted == set(), (
        f"{sorted(unsorted)}: pruned by prune_expired_rows (add a seeder in "
        "test_expired_rows_prune.py), with its operation, or kept as a record (say why)"
    )
    assert PRUNED_HERE <= with_state


# ---- R4, MW-09: one helper behind every prune command ----


def prune_command_classes() -> dict[str, Any]:
    return {
        name: load_command_class(app, name).__class__
        for name, app in get_commands().items()
        if name.startswith("prune_")
    }


def test_every_prune_command_is_scheduled_and_every_scheduled_prune_is_a_command():
    scheduled = {j.command for j in scheduling.prune_jobs() if j.command.startswith("prune_")}
    assert set(prune_command_classes()) == scheduled  # monitoring_* jobs keep partitions, not rows


def test_every_prune_command_is_built_on_the_one_shared_helper():
    from base.retention import PruneCommand

    commands = prune_command_classes()
    assert commands, "no prune command found"
    assert [n for n, cls in commands.items() if not issubclass(cls, PruneCommand)] == []


def test_every_prune_command_takes_dry_run_and_the_same_batch_size():
    defaults = set()
    for name, app in get_commands().items():
        if not name.startswith("prune_"):
            continue
        parser = load_command_class(app, name).create_parser("manage.py", name)
        options = {o: a for a in parser._actions for o in a.option_strings}
        assert "--dry-run" in options, f"{name}: no --dry-run"
        assert "--batch-size" in options, f"{name}: no --batch-size"
        defaults.add(options["--batch-size"].default)
    assert len(defaults) == 1, f"batch sizes differ between prune commands: {defaults}"
