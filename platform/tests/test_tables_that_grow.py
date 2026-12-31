"""Decision 0170, point 10.4: every table that grows with use has a retention period and a
scheduled prune. Each table of every loaded module is in one of two lists below; a new table is in
neither, so this fails until its author says which and, for a growing one, names the prune.

Then, for every growing table (R4): a row older than its retention is pruned, whatever its state,
unless a documented hold applies; a held row, and a younger row, are kept."""

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.db import connection
from django.db.models import Model, QuerySet
from django.utils import timezone

from base import scheduling
from base.accounts.models import (
    AccountToken,
    ApiToken,
    IdempotencyRecord,
    TrustedBrowser,
    User,
)
from base.accounts.services import system_actor
from base.audit.models import AuditEvent, ServerError
from base.configuration.values import settings_value
from base.tests.authority_helpers import make_user
from discovery.models import DriftProposal, Scan
from discovery.tests.test_prune_rescans import history, resource
from fleet.agents import protocol
from fleet.agents.models import AgentNonce, AgentTask, AgentTaskResult
from fleet.operations.models import (
    Approval,
    Operation,
    OperationTarget,
    OutboxEvent,
    PlanRevision,
    ResourceLease,
)
from fleet.tests.agents_helpers import make_agent
from server_config.models import SignedOrder
from tests.test_expired_rows_prune import STOPPED

# table -> (prune command, the setting that holds its retention, or "fixed" with the reason)
GROWS: dict[str, tuple[str, str]] = {
    "accounts_idempotencyrecord": ("prune_idempotency_keys", "fixed: 24 hours (decision 0133)"),
    "django_session": ("prune_sessions", "fixed: each row's own expiry"),
    "audit_servererror": ("prune_server_errors", "base.error_retention_days"),
    # One row per person told about a message; a read one is pruned by age.
    "mail_notification": ("mail_prune_notifications", "mail.notification_retention_days"),
    "audit_auditevent": ("prune_audit_events", "base.audit_retention_days"),
    "agents_agentnonce": ("prune_agent_nonces", "fixed: protocol.NONCE_RETENTION_SECONDS"),
    "agents_agenttask": ("prune_operations", "fleet.operation_retention_days"),
    "server_config_signedorder": ("prune_operations", "fleet.operation_retention_days"),
    "agents_agenttaskresult": ("prune_task_outputs", "fleet.task_output_retention_days"),
    "operations_operation": ("prune_operations", "fleet.operation_retention_days"),
    "operations_operationtarget": ("prune_operations", "fleet.operation_retention_days"),
    "operations_planrevision": ("prune_operations", "fleet.operation_retention_days"),
    "operations_outboxevent": ("prune_operations", "fleet.operation_retention_days"),
    "operations_resourcelease": ("prune_operations", "fleet.operation_retention_days"),
    "operations_approval": ("prune_operations", "fleet.operation_retention_days"),
    "discovery_scan": ("prune_rescans", "discovery.rescan_retention_days"),
    # M06-2: partitioned; the prune drops whole day and month partitions, after the roll-up.
    "monitoring_sample": ("monitoring_partitions", "monitoring.raw_retention_days"),
    "monitoring_sample_average": ("monitoring_partitions", "monitoring.average_retention_days"),
    "monitoring_delivery": ("monitoring_prune_deliveries", "monitoring.delivery_retention_days"),
    # 0178 point 2: a row that expires, is used or is revoked goes 30 days after it stops.
    "accounts_accounttoken": ("prune_expired_rows", "base.token_retention_days"),
    "accounts_apitoken": ("prune_expired_rows", "base.token_retention_days"),
    "accounts_trustedbrowser": ("prune_expired_rows", "base.token_retention_days"),
    "usersessions_usersession": ("prune_sessions", "fixed: goes with its session"),
    "agents_enrollmenttoken": ("prune_expired_rows", "base.token_retention_days"),
    "account_emailconfirmation": ("prune_expired_rows", "base.token_retention_days"),
    # 0178 point 3: a settled proposal lets go of its scan and goes after the operation retention.
    "discovery_driftproposal": ("prune_drift_proposals", "fleet.operation_retention_days"),
    "monitoring_logrequest": ("prune_expired_rows", "base.token_retention_days"),
    # The Git host chooses the names. One that is gone there and that no environment uses goes.
    "source_branch": ("source_prune_commits", "source.gone_branch_days"),
    # The setting is a number of commits for each branch, not of days.
    "source_commit": ("source_prune_commits", "source.commits_per_branch"),
    "source_branchcommit": ("source_prune_commits", "source.commits_per_branch"),
    # What a commit holds goes with it.
    "source_commitmodule": ("source_prune_commits", "source.commits_per_branch"),
    "source_commitproblem": ("source_prune_commits", "source.commits_per_branch"),
}

# Tables whose size follows what people configure (clients, servers, roles, views), not use; one
# row per thing that exists. A growing table does not belong here.
BOUNDED = {
    "account_emailaddress",
    "accounts_columnpreference", "accounts_externalid", "accounts_grant",
    "accounts_interfacepreference", "accounts_navigationentry", "accounts_personcapability",
    "accounts_role", "accounts_rolecapability", "accounts_savedfilter",
    "accounts_user", "agents_agent", "agents_host",
    "audit_auditeventtype", "auth_group", "auth_permission", "configuration_setting",
    "configuration_settingvalue",
    "deploy_deployment",  # the history of an environment, deleted with it
    "discovery_placename", "discovery_relation", "discovery_resource", "django_content_type",
    "mail_server_mailserver", "mfa_authenticator",
    "backup_storage_destination",  # a person adds and deletes each one
    "backup_storage_recoverykey",  # one row per recovery key there ever was
    "modules_module", "monitoring_alertrecipient", "monitoring_channel", "monitoring_metric",
    "monitoring_probeslot", "operations_resourcefence",
    "tenancy_client", "tenancy_clientcontact",
    "tenancy_environment", "tenancy_partnerinstallation", "tenancy_project", "tenancy_team",
    "accounts_user_groups", "accounts_user_user_permissions", "auth_group_permissions",
    "source_environmentbranch",  # at most one row per environment
    "source_forgottencopy",  # one row per deleted repository, until its copy is gone
    "server_config_environmentsetup",  # one row per part of an environment on its server
    "server_config_lastnumber",  # one row per environment: signing an order overwrites it
    "source_repository",  # a person adds and deletes each one
    "vault_secret",  # one row per named secret: replace overwrites it, delete removes it
    "mail_attachment",  # one row per file of a message, deleted with it, kept for good otherwise
    "mail_follower",  # one row per person and record they follow, deleted with the record
    "mail_follower_subtypes",  # the few subtypes a follower chose, deleted with the follower
    "mail_subtype",  # one row per subtype a module declares
    "mail_personsettings",  # one row per person
}  # fmt: skip

# MW-19: tables no model owns (the cache table, Django's bookkeeping). A new one is noticed only
# because the test reads the database, not the models.
RAW_BOUNDED = {"shiso_cache", "django_migrations"}

# BASE-18: a table with an `expires_at` field cannot be BOUNDED, unless its expired rows are the
# record of something. Each exception says why.
KEPT_AFTER_EXPIRY = {
    "accounts_grant": "an expired grant stays as the record of who could do what",
}


def tables() -> set[str]:
    return {m._meta.db_table for m in apps.get_models(include_auto_created=True)}


def database_tables() -> set[str]:
    with connection.cursor() as cursor:
        # A partition belongs to the table it partitions, not a table of its own.
        cursor.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relispartition"
        )
        return {name for (name,) in cursor.fetchall()}


def test_every_table_is_either_growing_with_a_prune_or_bounded():
    unsorted = tables() - set(GROWS) - BOUNDED
    assert unsorted == set(), (
        f"{sorted(unsorted)}: add each to GROWS with its prune command and retention setting, "
        "or to BOUNDED if its size follows configuration, not use"
    )
    assert not set(GROWS) & BOUNDED
    assert (set(GROWS) | BOUNDED) - tables() == set(), "a listed table no longer exists"


@pytest.mark.django_db
def test_no_table_in_the_database_is_unlisted_raw_ones_included():
    assert database_tables() - tables() - RAW_BOUNDED == set(), "a table no model owns"


def test_a_table_with_an_expiry_is_not_bounded_unless_its_expired_rows_are_a_record():
    expiring = {
        m._meta.db_table
        for m in apps.get_models()
        if "expires_at" in {f.name for f in m._meta.fields}
    }
    wrong = (expiring & BOUNDED) - set(KEPT_AFTER_EXPIRY)
    assert wrong == set(), f"{sorted(wrong)}: expired rows pile up; add to GROWS with a prune"
    assert set(KEPT_AFTER_EXPIRY) <= BOUNDED


def test_a_prune_command_lives_in_the_module_that_owns_the_table_or_one_it_depends_on():
    """FL-04, D11, MW-20: a lower module's retention must not need a higher module."""
    modules = {m.name: m for m in settings.SHISO_MODULES}

    def owner(app_name: str) -> str:
        return next(m.name for m in modules.values() if app_name in m.apps)

    def reach(name: str) -> set[str]:
        seen: set[str] = set()
        todo = [name]
        while todo:
            here = todo.pop()
            if here not in seen:
                seen.add(here)
                todo += modules[here].manifest.get("depends", [])
        return seen

    table_module = {
        m._meta.db_table: owner(m._meta.app_config.name)
        for m in apps.get_models(include_auto_created=True)
        if any(m._meta.app_config.name in mod.apps for mod in modules.values())
    }
    command_module = {j.command: j.owner_module for j in scheduling.prune_jobs()}
    wrong = [
        f"{table}: {command} is in {command_module[command]}, the table in {table_module[table]}"
        for table, (command, _) in GROWS.items()
        if command in command_module
        and table in table_module
        and command_module[command] not in reach(table_module[table])
    ]
    assert wrong == []


def test_the_database_privilege_check_is_written_once():
    """MW-08: a prune that needs a privilege asks `require_privilege` in `base/retention.py`."""
    root = Path(__file__).resolve().parents[1]
    found = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if "tests" not in p.parts
        and p != root / "base" / "retention.py"
        and "has_table_privilege" in p.read_text("utf-8")
    ]
    assert found == []


@pytest.mark.django_db
def test_every_growing_table_has_a_scheduled_prune_and_a_retention_period():
    scheduled = {job.command for job in scheduling.prune_jobs()}
    for table, (command, retention) in GROWS.items():
        assert command in scheduled, f"{table}: {command} is not scheduled"
        assert retention.startswith("fixed:") or int(settings_value(retention)) >= 1, (
            table,
            retention,
        )


@pytest.mark.django_db
def test_the_retention_periods_the_owner_chose():
    assert settings_value("base.audit_retention_days") == 455
    assert settings_value("fleet.operation_retention_days") == 455
    assert settings_value("fleet.task_output_retention_days") == 90


def test_no_log_line_is_stored_in_any_table():
    """Decision 0170, point 10.1: logs are read from the server and never stored. No model has a
    field meant for log text."""
    names = {"log", "logs", "log_line", "log_lines", "log_text", "stdout", "stderr"}
    for model in apps.get_models():
        fields = {f.name for f in model._meta.get_fields()}
        assert not fields & names, (model._meta.label, fields & names)


# ---- R4: every growing table, an old row goes whatever its state, unless a hold applies ----

# Run every few minutes or hourly on rows that simply expire: no audit row each time.
NO_AUDIT_ROW = {"prune_agent_nonces", "prune_sessions", "prune_idempotency_keys"}
FIXED_AGES = {  # table -> (old, fresh): how long ago the row was written, or expired
    "accounts_idempotencyrecord": (timedelta(hours=25), timedelta(hours=23)),
    "django_session": (timedelta(hours=1), -timedelta(hours=1)),
    "usersessions_usersession": (timedelta(hours=1), -timedelta(hours=1)),
    "agents_agentnonce": (
        timedelta(seconds=protocol.NONCE_RETENTION_SECONDS + 60),
        timedelta(seconds=1),
    ),
}
OLD_OPERATION = {"operations": 456, "rescans": 31}  # days; the retentions are 455 and 30
KINDS = {"operations": ("prune_operations", "op-{}"), "rescans": ("prune_rescans", "rescan:{}")}


def ago(age: timedelta):
    return timezone.now() - age


def op_family(op: Operation) -> dict[str, QuerySet[Any]]:
    return {
        "operations_operation": Operation.objects.filter(pk=op.pk),
        "operations_operationtarget": OperationTarget.objects.filter(operation=op),
        "operations_planrevision": PlanRevision.objects.filter(operation=op),
        "operations_approval": Approval.objects.filter(operation=op),
        "operations_outboxevent": OutboxEvent.objects.filter(operation=op),
        "operations_resourcelease": ResourceLease.objects.filter(operation=op),
        "agents_agenttask": AgentTask.objects.filter(operation=op),
        "agents_agenttaskresult": AgentTaskResult.objects.filter(task__operation=op),
        "discovery_scan": Scan.objects.filter(operation=op),
        "server_config_signedorder": SignedOrder.objects.filter(task__operation=op),
    }


def seed_operation(table: str):
    """A finished operation with a row in every table that hangs off one; returns `table`'s rows."""

    def seed(age: timedelta) -> QuerySet[Any]:
        host = make_agent()[0].host
        key = f"rescan:{uuid.uuid4().hex}" if table == "discovery_scan" else uuid.uuid4().hex
        op, _ = history(host, key=key, age=age.days)
        if not key.startswith("rescan:"):  # a re-scan has none; one would keep it
            Approval.objects.create(
                operation=op,
                plan_revision=op.plan_revisions.get(),
                approver=op.principal,
                plan_digest="d",
                approved_at=ago(age),
            )
        SignedOrder.objects.create(task=AgentTask.objects.get(operation=op), text="{}")
        if table == "agents_agenttaskresult":  # only its output goes, at the result's own age
            Operation.objects.filter(pk=op.pk).update(updated_at=timezone.now())
            rows = AgentTaskResult.objects.filter(task__operation=op)
            rows.update(output={"stdout": "x"}, received_at=ago(age))
            return rows
        return op_family(op)[table]

    return seed


def days_of(age: timedelta) -> float:
    return age.total_seconds() / 86400


def settled_proposal(days: float) -> QuerySet[Any]:
    host = make_agent()[0].host
    scan, other = history(host, age=1)[1], history(host, age=1)[1]
    row = DriftProposal.objects.create(
        resource=resource(host, first=other, last=other, name=uuid.uuid4().hex),
        scan=scan,
        changes={},
        state=DriftProposal.State.ACCEPTED,
        resolved_at=ago(timedelta(days=days)),
    )
    return DriftProposal.objects.filter(pk=row.pk)


def user() -> User:
    return make_user(f"t{uuid.uuid4().hex[:8]}")


def idempotency_record(age: timedelta) -> QuerySet[Any]:
    row = IdempotencyRecord.objects.create(user=user(), key=uuid.uuid4().hex, request_hash="x")
    IdempotencyRecord.objects.filter(pk=row.pk).update(created_at=ago(age))
    return IdempotencyRecord.objects.filter(pk=row.pk)


def api_token(age: timedelta) -> QuerySet[Any]:
    who = user()
    row = ApiToken.objects.create(
        service_account=who, created_by=who, prefix=uuid.uuid4().hex[:8],
        token_hash=uuid.uuid4().hex, expires_at=ago(age),
    )  # fmt: skip
    return ApiToken.objects.filter(pk=row.pk)


def one(model: type[Model], **fields: Any) -> QuerySet[Any]:
    return model._default_manager.filter(pk=model._default_manager.create(**fields).pk)


def read_notification(age: timedelta) -> QuerySet[Any]:
    """A notification read `age` ago, on a message of its own."""
    message = apps.get_model("mail", "Message").objects.create(
        model="tenancy.client", record_id="0", kind="note", body="x"
    )
    return one(apps.get_model("mail", "Notification"), message=message, person=user(),
               channel="bell", read_at=ago(age))  # fmt: skip


def delivery_row(age: timedelta) -> QuerySet[Any]:
    from base.tenancy.models import Client, Environment, Project
    from monitoring.models import Channel, Delivery
    from monitoring.tests.channel_helpers import make_incident

    name = uuid.uuid4().hex[:12]
    client = Client.objects.create(name=name, slug=name)
    project = Project.objects.create(name=name, client=client)
    env = Environment.objects.create(project=project, client=client, name=name, kind="production")
    row = Delivery.objects.create(
        channel=Channel.objects.get(kind="in_app"),
        incident=make_incident(env),
        message_kind="opened",
    )
    Delivery.objects.filter(pk=row.pk).update(created_at=ago(age))
    return Delivery.objects.filter(pk=row.pk)


def branch_row(age: timedelta) -> QuerySet[Any]:
    """A branch that is gone at the Git host since `age`, or still there."""
    from base.tenancy.models import Client, Project
    from source.models import Branch, Repository

    name = uuid.uuid4().hex[:12]
    client = Client.objects.create(name=name, slug=name)
    project = Project.objects.create(name=name, client=client)
    repository = Repository.objects.create(project=project, address=f"https://{name}.test/a.git")
    since = ago(age) if age > timedelta(0) else None
    return one(Branch, repository=repository, name="main", commit="0" * 40, gone_since=since)


def commit_row(age: timedelta, model: str) -> QuerySet[Any]:
    """A commit with as many newer ones on its branch as `age` has days."""
    from source.models import BranchCommit, Commit

    branch, now = branch_row(-age).get(), timezone.now()
    repository = branch.repository
    for at in range(int(days_of(age)) + 1):
        commit = Commit.objects.create(
            repository=repository, number=f"{at:040x}", committed_at=now - timedelta(minutes=at)
        )
        link = BranchCommit.objects.create(branch=branch, commit=commit)
    oldest = commit if model == "Commit" else link
    return type(oldest).objects.filter(pk=oldest.pk)


def commit_part(age: timedelta, model: str) -> QuerySet[Any]:
    """A module or a problem of such a commit."""
    from source.models import CommitModule, CommitProblem

    commit = commit_row(age, "Commit").get()
    if model == "CommitModule":
        return one(CommitModule, commit=commit, folder="shop", name="shop", position=0)
    return one(CommitProblem, commit=commit, kind="lfs", text="x", stops=True)


SEEDERS = {
    "source_branch": branch_row,
    "source_commitmodule": lambda age: commit_part(age, "CommitModule"),
    "source_commitproblem": lambda age: commit_part(age, "CommitProblem"),
    "source_commit": lambda age: commit_row(age, "Commit"),
    "source_branchcommit": lambda age: commit_row(age, "BranchCommit"),
    "mail_notification": read_notification,  # every GROWS table needs a seeder
    "accounts_idempotencyrecord": idempotency_record,
    "django_session": lambda age: one(
        Session, session_key=uuid.uuid4().hex, session_data="", expire_date=ago(age)
    ),
    "audit_servererror": lambda age: one(
        ServerError,
        error_id=uuid.uuid4().hex,
        occurred_at=ago(age),
        method="GET",
        path="/",
        version="v",
        exception_type="E",
        message="m",
        traceback="t",
    ),  # fmt: skip
    "audit_auditevent": lambda age: one(AuditEvent, occurred_at=ago(age), action="test.old"),
    "agents_agentnonce": lambda age: one(AgentNonce, key=uuid.uuid4().hex, created_at=ago(age)),
    "accounts_accounttoken": lambda age: one(
        AccountToken, token_hash=uuid.uuid4().hex, user=user(), expires_at=ago(age)
    ),
    "accounts_apitoken": api_token,
    "usersessions_usersession": lambda age: (
        one(Session, session_key=(key := uuid.uuid4().hex), session_data="", expire_date=ago(age)),
        one(apps.get_model("usersessions", "UserSession"), user=user(), session_key=key, ip="::1"),
    )[1],
    "accounts_trustedbrowser": lambda age: one(
        TrustedBrowser, user=user(), token_hash=uuid.uuid4().hex, label="b", expires_at=ago(age)
    ),
    "agents_enrollmenttoken": lambda age: STOPPED["enrollment-token-expired"](days_of(age)),
    "account_emailconfirmation": lambda age: STOPPED["email-confirmation-sent"](days_of(age)),
    "monitoring_logrequest": lambda age: STOPPED["log-request-expired"](days_of(age)),
    "discovery_driftproposal": lambda age: settled_proposal(days_of(age)),
    "monitoring_delivery": delivery_row,
    **{table: seed_operation(table) for table in op_family(Operation(pk=uuid.uuid4()))},
}


# M06-2: a partitioned table loses whole partitions, not rows; monitoring/tests/test_partitions.py
# runs the same old-goes, young-stays check on partitions, after their roll-up.
PARTITIONED = {"monitoring_sample", "monitoring_sample_average"}


def retention_ages(table: str) -> tuple[timedelta, timedelta]:
    if table in FIXED_AGES:
        return FIXED_AGES[table]
    days = int(settings_value(GROWS[table][1]))
    return timedelta(days=days + 1), timedelta(days=days - 1)


def alive(rows: QuerySet[Any]) -> bool:
    """A row still counts when it exists; an agent result counts until its output is cleared."""
    if rows.model is AgentTaskResult:
        rows = rows.filter(output__isnull=False)
    return rows.exists()


def test_every_growing_table_has_a_seeder():
    assert set(SEEDERS) == set(GROWS) - PARTITIONED, "add a seeder for each growing table"


@pytest.mark.django_db
@pytest.mark.parametrize("table", sorted(set(GROWS) - PARTITIONED))
def test_a_row_older_than_its_retention_is_pruned_and_a_younger_one_kept(table):
    command, _ = GROWS[table]
    old_age, fresh_age = retention_ages(table)
    old, fresh = SEEDERS[table](old_age), SEEDERS[table](fresh_age)
    assert alive(old) and alive(fresh)

    call_command("prune", command, "--dry-run")
    assert alive(old), "--dry-run deleted something"
    assert not AuditEvent.objects.filter(action__startswith="retention.").exists()

    call_command("prune", command)
    assert not alive(old), f"{table}: a row past its retention was not pruned"
    assert alive(fresh), f"{table}: a younger row was pruned"
    if command not in NO_AUDIT_ROW:
        event = AuditEvent.objects.get(action__startswith="retention.")
        assert event.actor == system_actor()


# ---- MW-02: an operation with no lease row was never pruned; and the documented holds ----


def seeded_operation(kind: str, **kw):
    host = make_agent()[0].host
    key = KINDS[kind][1].format(uuid.uuid4().hex)
    return history(host, key=key, age=OLD_OPERATION[kind], **kw), host


@pytest.mark.django_db
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("leased", [True, False], ids=["with-lease", "no-lease-row"])
@pytest.mark.parametrize("state", ["succeeded", "failed", "canceled"])
def test_an_old_finished_operation_is_pruned_with_or_without_a_lease_row(kind, leased, state):
    (op, _), _ = seeded_operation(kind, state=state)
    if not leased:
        ResourceLease.objects.filter(operation=op).delete()

    call_command("prune", KINDS[kind][0])

    left = {t: rows.count() for t, rows in op_family(op).items() if rows.exists()}
    assert left == {}, f"still there after the prune: {left}"


@pytest.mark.django_db
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("hold", ["running", "needs_attention", "open_lease", "scan_in_use"])
def test_an_operation_that_is_held_is_kept_with_every_row(kind, hold):
    state = hold if hold in ("running", "needs_attention") else "succeeded"
    (op, scan), host = seeded_operation(kind, state=state)
    if hold == "open_lease":
        ResourceLease.objects.filter(operation=op).update(released_at=None)
    if hold == "scan_in_use":
        resource(host, first=scan, last=scan)
    before = {t: rows.count() for t, rows in op_family(op).items()}

    call_command("prune", KINDS[kind][0])

    assert {t: rows.count() for t, rows in op_family(op).items()} == before


@pytest.mark.django_db
def test_a_used_account_token_and_a_revoked_api_token_go_before_they_expire():
    days = int(settings_value("base.token_retention_days"))
    gone = ago(timedelta(days=days + 1))
    who = user()
    used = AccountToken.objects.create(
        token_hash="u" * 64, user=who, used_at=gone, expires_at=ago(-timedelta(days=30))
    )
    revoked = ApiToken.objects.create(
        service_account=who, created_by=who, prefix="revoked1", token_hash="r" * 64, revoked_at=gone
    )
    live = ApiToken.objects.create(
        service_account=who, created_by=who, prefix="live0001", token_hash="l" * 64
    )

    call_command("prune", "prune_expired_rows")

    assert not AccountToken.objects.filter(pk=used.pk).exists()
    assert not ApiToken.objects.filter(pk=revoked.pk).exists()
    assert ApiToken.objects.filter(pk=live.pk).exists()


@pytest.mark.django_db
def test_a_token_used_or_revoked_inside_the_grace_period_is_kept():
    days = int(settings_value("base.token_retention_days"))
    inside = ago(timedelta(days=days - 1))
    who = user()
    used = AccountToken.objects.create(
        token_hash="v" * 64, user=who, used_at=inside, expires_at=ago(-timedelta(days=30))
    )
    revoked = ApiToken.objects.create(
        service_account=who,
        created_by=who,
        prefix="revoked2",
        token_hash="s" * 64,
        revoked_at=inside,
    )

    call_command("prune", "prune_expired_rows")

    assert AccountToken.objects.filter(pk=used.pk).exists()
    assert ApiToken.objects.filter(pk=revoked.pk).exists()


@pytest.mark.django_db
def test_the_monitoring_tables_fail_the_check_when_their_prune_is_not_scheduled(monkeypatch):
    """M06-2 (g): proof that the scheduled-prune check reads the new tables: without the job
    `monitoring_partitions` it fails, with it it passes."""
    every_job = scheduling.prune_jobs()
    assert {"monitoring_sample", "monitoring_sample_average"} <= set(GROWS)
    assert "monitoring_partitions" in {job.command for job in every_job}
    test_every_growing_table_has_a_scheduled_prune_and_a_retention_period()
    monkeypatch.setattr(
        scheduling,
        "prune_jobs",
        lambda: [j for j in every_job if j.command != "monitoring_partitions"],
    )
    with pytest.raises(AssertionError, match="monitoring_partitions is not scheduled"):
        test_every_growing_table_has_a_scheduled_prune_and_a_retention_period()
