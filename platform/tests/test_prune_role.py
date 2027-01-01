"""Decision 0182 point 3: the prune worker's own database role, `shiso_prune`, which may
only delete rows older than each table's keep period. The rule is the database's (a trigger,
`shiso_keep`), so these tests speak SQL as that role. Decision 0181 point 16: nobody, the schema
owner included, deletes a person's audit row younger than 365 days.

Needs the roles of `deploy/dev/postgres-init` with `SHISO_PRUNE_DB_PASSWORD` (`tests/settings.py`
moves it to `SHISO_TEST_PRUNE_DB_PASSWORD`), and the superuser
variables that script reads (PGUSER/PGPASSWORD or POSTGRES_USER/POSTGRES_PASSWORD)."""

import fcntl
import os
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import psycopg
import pytest
import yaml
from cryptography.fernet import Fernet
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from base import retention, scheduling
from base.accounts.services import system_actor
from base.audit.models import AuditEvent, ServerError
from base.configuration import services
from base.configuration.models import Setting
from base.tests.authority_helpers import make_user
from base.tests.environment import PLATFORM_DIR
from discovery.tests.test_prune_rescans import history, resource
from fleet.agents.models import AgentTask, AgentTaskResult
from fleet.operations.models import (
    Approval,
    Operation,
    OperationTarget,
    OutboxEvent,
    PlanRevision,
    ResourceLease,
)
from fleet.tests.agents_helpers import make_agent
from monitoring.models import Channel, Delivery, Incident
from monitoring.tests.channel_helpers import make_incident
from server_config.models import SignedOrder

pytestmark = pytest.mark.django_db(transaction=True)

ROOT = PLATFORM_DIR.parent
ROLES = ROOT / "deploy" / "dev" / "postgres-init" / "02-shiso-roles.sh"
# table -> primary key column of the rows the role may delete
PROTECTED = {
    "audit_auditevent": "id",
    "audit_servererror": "error_id",
    "operations_operation": "id",
    "operations_operationtarget": "id",
    "operations_planrevision": "id",
    "operations_approval": "id",
    "operations_outboxevent": "id",
    "operations_resourcelease": "id",
    "agents_agenttask": "id",
    "agents_agenttaskresult": "id",
    "server_config_signedorder": "id",
    "discovery_scan": "id",
    "monitoring_delivery": "id",
}
# the runtime role adds and reads rows of these, never changes or removes them
APPEND_ONLY = [
    "accounts_externalid",
    "audit_auditevent",
    "audit_servererror",
    "operations_planrevision",
    "agents_agenttaskresult",
    "monitoring_sample",
    "monitoring_sample_average",
]
# the runtime role changes rows of these, never removes them
NOT_REMOVED = ["agents_agenttask", "operations_approval", "operations_operation"]
OLD_COMMANDS = [
    "prune_idempotency_keys", "prune_sessions", "prune_expired_rows", "prune_server_errors",
    "prune_audit_events", "prune_rescans", "prune_drift_proposals", "prune_agent_nonces",
    "prune_operations", "prune_task_outputs", "monitoring_prune_incidents",
    "monitoring_prune_deliveries",
]  # fmt: skip


def psql_env(database: str = "") -> dict[str, str]:
    return dict(os.environ) | {
        "PGHOST": os.environ["SHISO_DB_HOST"],
        "PGPORT": os.environ.get("SHISO_DB_PORT", "5432"),
        "SHISO_PLATFORM_DB": database or connection.settings_dict["NAME"],
        "SHISO_PRUNE_DB_PASSWORD": prune_password(),
    }


def prune_password() -> str:
    return os.environ["SHISO_TEST_PRUNE_DB_PASSWORD"]


def run_script(script: Path, env: dict[str, str]) -> None:
    with open(Path(tempfile.gettempdir()) / "shiso-roles.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # two workers altering one role at once would fail
        done = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def apply_roles(database: str = "") -> None:
    """The real role script, against this test database: what an install, and an upgrade of an
    existing database, run."""
    run_script(ROLES, psql_env(database))


@pytest.fixture(autouse=True)
def roles(transactional_db: None) -> None:
    apply_roles()
    grant_runtime_rights()


def grant_runtime_rights() -> None:
    """A test database has none of the default rights that give the runtime role an installed
    database's tables (`test_role_script.py` checks those on a real one)."""
    with connect("shiso_migrate") as owner:
        owner.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO shiso_app"
        )
        owner.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO shiso_app")
        for table in APPEND_ONLY:
            owner.execute(f"REVOKE UPDATE, DELETE ON {table} FROM shiso_app")
        for table in NOT_REMOVED:
            owner.execute(f"REVOKE DELETE ON {table} FROM shiso_app")


def connect(role: str) -> psycopg.Connection:
    password = {
        "shiso_prune": "SHISO_TEST_PRUNE_DB_PASSWORD",
        "shiso_app": "SHISO_DB_PASSWORD",
        "shiso_migrate": "SHISO_MIGRATE_DB_PASSWORD",
    }[role]
    return psycopg.connect(
        host=os.environ["SHISO_DB_HOST"],
        port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname=connection.settings_dict["NAME"],
        user=role,
        password=os.environ[password],
        autocommit=True,
    )


@pytest.fixture
def prune() -> Iterator[psycopg.Connection]:
    with connect("shiso_prune") as conn:
        yield conn


@pytest.fixture
def app() -> Iterator[psycopg.Connection]:
    with connect("shiso_app") as conn:
        yield conn


def ago(days: float) -> Any:
    return timezone.now() - timedelta(days=days)


def audit_row(days: float, *, system: bool = False, action: str = "test.old", **fields: Any) -> int:
    if "actor" not in fields:
        fields["actor"] = system_actor() if system else make_user(f"p{uuid.uuid4().hex[:8]}")
    return AuditEvent.objects.create(occurred_at=ago(days), action=action, **fields).pk


def error_row(days: float) -> str:
    return ServerError.objects.create(
        error_id=uuid.uuid4().hex, occurred_at=ago(days), method="GET", path="/", version="v",
        exception_type="E", message="m", traceback="t",
    ).pk  # fmt: skip


def family(age: int, *, rescan: bool = False, state: str = "succeeded") -> dict[str, Any]:
    """A finished operation `age` days old with a row in every table under it; table -> pk."""
    host = make_agent()[0].host
    key = f"rescan:{uuid.uuid4().hex}" if rescan else uuid.uuid4().hex
    op, scan = history(host, key=key, age=age, state=state)
    if rescan:
        Operation.objects.filter(pk=op.pk).update(principal=system_actor())
    approval = Approval.objects.create(
        operation=op, plan_revision=op.plan_revisions.get(), approver=op.principal, plan_digest="d"
    )
    task = AgentTask.objects.get(operation=op)
    dated(op.pk, age)
    return {
        "operations_operation": op.pk,
        "operations_operationtarget": OperationTarget.objects.get(operation=op).pk,
        "operations_planrevision": PlanRevision.objects.get(operation=op).pk,
        "operations_approval": approval.pk,
        "operations_outboxevent": OutboxEvent.objects.get(operation=op).pk,
        "operations_resourcelease": ResourceLease.objects.get(operation=op).pk,
        "agents_agenttask": task.pk,
        "server_config_signedorder": SignedOrder.objects.create(task=task, text="{}").pk,
        "agents_agenttaskresult": AgentTaskResult.objects.filter(task=task)[0].pk,
        "discovery_scan": scan.pk,
    }


def delivery(days: float, **incident: Any) -> int:
    """A line of the delivery log written `days` days ago, for an incident of its own."""
    row = Delivery.objects.create(
        channel=Channel.objects.get(kind="in_app"),
        incident=make_incident(cast(Any, None), state="recovered", **incident),
        message_kind="opened",
    )
    Delivery.objects.filter(pk=row.pk).update(created_at=ago(days))
    return row.pk


def dated(operation: uuid.UUID, age: float) -> None:
    """The operation and the rows that carry a date of their own, as if made `age` days ago."""
    Operation.objects.filter(pk=operation).update(created_at=ago(age))
    PlanRevision.objects.filter(operation=operation).update(created_at=ago(age))
    Approval.objects.filter(operation=operation).update(approved_at=ago(age))
    AgentTaskResult.objects.filter(task__operation=operation).update(received_at=ago(age))


def delete(conn: psycopg.Connection, table: str, pk: Any) -> None:
    """Delete one row, then roll back: only the trigger and the grants are under test here (the
    foreign keys are deferred to a commit that never comes)."""
    with conn.transaction(force_rollback=True):
        assert (
            conn.execute(f"DELETE FROM {table} WHERE {PROTECTED[table]} = %s", [pk]).rowcount == 1
        )


def refused(conn: psycopg.Connection, table: str, pk: Any) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="keep period"):
        delete(conn, table, pk)


def set_value(key: str, value: str) -> None:
    """Straight into the table, past the form's floor: what the runtime role can do."""
    assert Setting.objects.filter(key=key).update(value=value) == 1


# ---- the role cannot delete a young row; it can delete an old one ------------------------


def test_the_role_cannot_delete_a_young_row_and_can_delete_an_old_one(prune):
    young, old = family(100), family(460)
    for table, pk in young.items():
        refused(prune, table, pk)
    for table, pk in old.items():
        delete(prune, table, pk)


def test_an_unfinished_operation_keeps_its_rows_whatever_its_age(prune):
    for table, pk in family(460, state="running").items():
        refused(prune, table, pk)


def test_a_rescan_is_judged_by_the_rescan_period(prune):
    young, old = family(10, rescan=True), family(31, rescan=True)
    for table, pk in young.items():
        refused(prune, table, pk)
    for table, pk in old.items():
        delete(prune, table, pk)


def test_server_errors_and_audit_rows_go_only_after_their_period(prune):
    refused(prune, "audit_servererror", error_row(10))
    delete(prune, "audit_servererror", error_row(31))
    refused(prune, "audit_auditevent", audit_row(454))
    delete(prune, "audit_auditevent", audit_row(456))
    refused(prune, "audit_auditevent", audit_row(10, system=True))
    delete(prune, "audit_auditevent", audit_row(31, system=True))
    refused(prune, "audit_auditevent", audit_row(300, system=True, action="retention.x_pruned"))


def test_a_line_of_the_delivery_log_goes_only_after_its_period(prune):
    refused(prune, "monitoring_delivery", delivery(29))
    delete(prune, "monitoring_delivery", delivery(31))
    set_value("monitoring.delivery_retention_days", "60")
    refused(prune, "monitoring_delivery", delivery(59))


def test_a_row_is_kept_until_its_own_date_is_past_the_period(prune):
    """An operation that looks old does not take a younger plan, approval or result with it."""
    for table, column in (
        ("operations_operation", "created_at"),
        ("operations_planrevision", "created_at"),
        ("operations_approval", "approved_at"),
        ("agents_agenttaskresult", "received_at"),
    ):
        rows = family(460)
        with connect("shiso_migrate") as owner:
            owner.execute(f"UPDATE {table} SET {column} = now() WHERE id = %s", [rows[table]])
        refused(prune, table, rows[table])


@pytest.mark.parametrize("value", ["1", "100"])
def test_a_finished_operation_is_kept_a_year_whatever_the_setting_says(prune, value):
    Setting.objects.filter(key="fleet.operation_retention_days").update(floor=1, value=value)
    for table, pk in family(retention.KEEP_AT_LEAST_DAYS - 1).items():
        refused(prune, table, pk)
    for table, pk in family(retention.KEEP_AT_LEAST_DAYS + 1).items():
        delete(prune, table, pk)


def test_only_an_operation_of_the_system_actor_counts_as_a_rescan(prune):
    rows = family(100, rescan=True)
    Operation.objects.filter(pk=rows["operations_operation"]).update(principal=make_user("person"))
    for table, pk in rows.items():
        refused(prune, table, pk)


def test_which_audit_rows_have_the_short_period(prune):
    """What the prunes delete early: a routine row of the system actor, and a row nobody or the
    system actor wrote about an operation, a task or a scan. Everything else is kept long."""
    failed = AuditEvent.Outcome.FAILED
    about: dict[str, Any] = {"target_type": "agents.agenttask", "target_id": "x"}
    for short in (
        audit_row(31, system=True),
        audit_row(31, system=True, outcome=failed, **about),
        audit_row(31, actor=None, **about),
    ):
        delete(prune, "audit_auditevent", short)
    for kept in (
        audit_row(40, actor=None, action="agent.enrolled", target_type="agents.agent"),
        audit_row(40, actor=None),
        audit_row(40, system=True, outcome=failed),
        audit_row(40, **about),
    ):
        refused(prune, "audit_auditevent", kept)


# ---- the runtime role cannot change what a keep rule goes by ------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE accounts_externalid SET res_id = '0' WHERE name = 'accounts_user_system'",
        "DELETE FROM accounts_externalid WHERE name = 'accounts_user_system'",
        "UPDATE operations_operation SET id = gen_random_uuid()",
        "UPDATE operations_operation SET idempotency_key = 'rescan:' || id",
        "UPDATE operations_operation SET created_at = now() - interval '3 years'",
        "UPDATE operations_operation SET principal_id = (SELECT id FROM accounts_user"
        " WHERE is_archived LIMIT 1)",
        "UPDATE agents_agenttask SET id = gen_random_uuid()",
        "UPDATE agents_agenttask SET operation_id = gen_random_uuid()",
        "UPDATE operations_approval SET id = id + 1000",
        "UPDATE operations_approval SET operation_id = gen_random_uuid()",
        "UPDATE operations_approval SET approved_at = now() - interval '3 years'",
        "UPDATE monitoring_delivery SET id = id + 1000",
        "UPDATE monitoring_delivery SET created_at = now() - interval '3 years'",
        "DELETE FROM operations_operation",
        "DELETE FROM operations_approval",
        "DELETE FROM agents_agenttask",
    ],
)
def test_the_runtime_role_cannot_change_what_a_keep_rule_goes_by(app, sql):
    family(1)
    delivery(1)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app.execute(sql)


@pytest.mark.parametrize(
    "change",
    [
        "approver_id = (SELECT id FROM accounts_user WHERE is_archived LIMIT 1)",
        "plan_revision_id = (SELECT max(id) FROM operations_planrevision)",
        "plan_digest = 'another'",
    ],
)
def test_the_runtime_role_cannot_change_who_approved_what(app, change):
    family(1)
    family(1)  # another plan, which exists
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app.execute(f"UPDATE operations_approval SET {change}")


ENDED = "invalidated_at = now(), invalidation_reason = 'expired'"


@pytest.mark.parametrize(
    ("allowed", "taken_back"),
    [
        (
            "expires_at = expires_at - interval '1 minute'",
            "expires_at = expires_at + interval '1 s'",
        ),
        (ENDED, "invalidated_at = NULL"),
        (ENDED, "invalidated_at = invalidated_at - interval '1 year'"),
        (ENDED, "invalidation_reason = ''"),
    ],
    ids=["shortened", "ended", "when-it-ended", "why-it-ended"],
)
def test_the_runtime_role_can_end_an_approval_but_not_take_that_back(app, allowed, taken_back):
    family(1)
    assert app.execute(f"UPDATE operations_approval SET {allowed}").rowcount == 1
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app.execute(f"UPDATE operations_approval SET {taken_back}")


def test_the_runtime_role_still_moves_an_operation_and_its_rows_along(app):
    rows = family(1, state="running")
    for table, change in (
        ("operations_operation", "state = 'succeeded', updated_at = now(), result = '{}'"),
        ("operations_approval", "invalidated_at = now(), invalidation_reason = 'x'"),
        ("agents_agenttask", "state = 'failed', last_offered_at = now()"),
    ):
        done = app.execute(f"UPDATE {table} SET {change}, id = id WHERE id = %s", [rows[table]])
        assert done.rowcount == 1


def test_the_runtime_role_still_sends_a_delivery_and_removes_it_with_its_channel(app):
    """The log is the queue too, and it goes with its channel or incident, which people delete."""
    pk = delivery(1)
    sent = "UPDATE monitoring_delivery SET state = 'sent', attempts = 1, id = id WHERE id = %s"
    assert app.execute(sent, [pk]).rowcount == 1
    assert app.execute("DELETE FROM monitoring_delivery WHERE id = %s", [pk]).rowcount == 1


# ---- nothing but delete, and only on tables with a keep period ----------------------------


def test_the_role_holds_select_and_delete_on_the_protected_tables_and_nothing_else(prune):
    held: dict[str, set[str]] = {}
    for table, privilege, allowed in prune.execute(
        "SELECT c.relname, p, has_table_privilege(c.oid, p) FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace,"
        " unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p"
        " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm')"
    ).fetchall():
        if allowed:
            held.setdefault(table, set()).add(privilege)
    assert held == {table: {"SELECT", "DELETE"} for table in PROTECTED}
    assert not prune.execute(
        "SELECT 1 FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'"
        " AND a.attnum > 0 AND NOT a.attisdropped AND c.relkind IN ('r', 'p')"
        " AND (has_column_privilege(c.oid, a.attnum, 'UPDATE')"
        " OR has_column_privilege(c.oid, a.attnum, 'INSERT'))"
    ).fetchall()


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE audit_auditevent SET outcome = 'failed'",
        "INSERT INTO audit_servererror (error_id) VALUES ('x')",
        "UPDATE configuration_setting SET value = '1'",
        "SELECT * FROM accounts_user",
        "DELETE FROM django_session",
        "TRUNCATE audit_auditevent",
        "ALTER TABLE audit_auditevent DISABLE TRIGGER shiso_keep",
        "DROP TRIGGER shiso_keep ON audit_auditevent",
        "CREATE OR REPLACE FUNCTION shiso_keep_audit() RETURNS trigger LANGUAGE plpgsql"
        " AS $$ BEGIN RETURN OLD; END $$",
        "CREATE TABLE p35_probe (id int)",
        "SET session_replication_role = replica",
        "SET SESSION AUTHORIZATION shiso_migrate",
        "SET ROLE shiso_migrate",
    ],
)
def test_the_role_cannot_change_anything_but_delete(prune, sql):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        prune.execute(sql)


def may_delete(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace"
        " AND relkind IN ('r', 'p') AND has_table_privilege('shiso_prune', oid, 'DELETE')"
    ).fetchall()
    return {name for (name,) in rows}


def test_the_role_loses_a_table_whose_keep_rule_is_gone_or_off():
    with connect("shiso_migrate") as owner, owner.transaction(force_rollback=True):
        assert may_delete(owner) == set(PROTECTED)
        owner.execute("DROP TRIGGER shiso_keep ON audit_servererror")
        owner.execute("ALTER TABLE operations_approval DISABLE TRIGGER shiso_keep")
        owner.execute("SELECT shiso_prune_grants()")
        assert may_delete(owner) == set(PROTECTED) - {"audit_servererror", "operations_approval"}


def test_a_temporary_table_does_not_disturb_the_grants(app):
    app.execute("CREATE TEMP TABLE scratch (id int)")
    app.execute(
        "CREATE TRIGGER shiso_keep BEFORE UPDATE ON scratch"
        " FOR EACH ROW EXECUTE FUNCTION suppress_redundant_updates_trigger()"
    )
    with connect("shiso_migrate") as owner:
        owner.execute("SELECT shiso_prune_grants()")
        assert may_delete(owner) == set(PROTECTED)


def test_taking_the_keep_rules_back_takes_the_rights_back():
    """Also without the grants that run after `migrate`: taking a module out runs no such step."""
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("discovery", "0007_drift_proposal_scan_nullable")])
        with connect("shiso_migrate") as owner:
            assert may_delete(owner) == set(PROTECTED) - {"discovery_scan"}
        MigrationExecutor(connection).migrate([("monitoring", "0003_channels")])
        with connect("shiso_migrate") as owner:
            assert may_delete(owner) == set(PROTECTED) - {"discovery_scan", "monitoring_delivery"}
        MigrationExecutor(connection).migrate([("audit", "0004_client_link_without_constraint")])
        with connect("shiso_migrate") as owner:
            assert may_delete(owner) == set()
    finally:
        MigrationExecutor(connection).migrate(leaves)


# ---- the two things that are not a delete -------------------------------------------------


def old_output(days: int) -> int:
    pk: int = family(460)["agents_agenttaskresult"]
    AgentTaskResult.objects.filter(pk=pk).update(output={"stdout": "x"}, received_at=ago(days))
    return pk


def test_only_an_old_task_output_is_cleared_and_only_by_the_prune_role(prune, app):
    young, old = old_output(10), old_output(91)
    call = "SELECT shiso_prune_task_outputs(%s::bigint[])"
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app.execute(call, [[old]])
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="keep period"):
        prune.execute(call, [[old, young]])
    assert AgentTaskResult.objects.filter(pk__in=[young, old], output__isnull=False).count() == 2
    assert prune.execute(call, [[old]]).fetchone() == (1,)
    assert AgentTaskResult.objects.get(pk=old).output is None
    assert AgentTaskResult.objects.get(pk=young).output is not None


def test_an_output_that_arrives_during_the_call_is_not_cleared(prune):
    """The call waits for a table lock when the output arrives, so it has begun and not ended."""
    old, task = old_output(91), family(460)["agents_agenttask"]
    fresh = old + 1000

    def call() -> None:
        prune.execute("SELECT shiso_prune_task_outputs(%s::bigint[])", [[old, fresh]])

    with ThreadPoolExecutor(1) as pool, connect("shiso_migrate") as owner:
        with owner.transaction():
            owner.execute("LOCK TABLE agents_agenttaskresult IN SHARE ROW EXCLUSIVE MODE")
            running = pool.submit(call)
            waits = "SELECT 1 FROM pg_locks WHERE NOT granted AND pid = %s"
            for _ in range(100):
                if owner.execute(waits, [prune.info.backend_pid]).fetchone():
                    break
                time.sleep(0.02)
            else:
                pytest.fail("the call never waited for the lock")
            owner.execute(
                "INSERT INTO agents_agenttaskresult (id, task_id, state, output, error_code,"
                " journal_seq, fence, received_at) OVERRIDING SYSTEM VALUE"
                " VALUES (%s, %s, 'rejected', '{}', '', 9, 'current', now())",
                [fresh, task],
            )
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="keep period"):
            running.result()

    assert AgentTaskResult.objects.filter(pk__in=[old, fresh], output__isnull=False).count() == 2


def partitions(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid"
        " WHERE i.inhparent = 'monitoring_sample'::regclass"
    ).fetchall()
    return {name for (name,) in rows}


def test_only_an_old_partition_is_dropped_and_only_by_the_prune_role(prune, app):
    today = timezone.now().date()
    old = today - timedelta(days=60)
    create = "SELECT shiso_prune_create_partition('monitoring_sample', %s)"
    drop = "SELECT shiso_prune_drop_partition(%s)"
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app.execute(create, [old])
    with connect("shiso_migrate") as owner:
        owner.execute(create, [old])
    prune.execute(create, [today])
    old_name, new_name = f"monitoring_sample_p{old:%Y%m%d}", f"monitoring_sample_p{today:%Y%m%d}"
    assert {old_name, new_name} <= partitions(prune)
    assert app.execute(
        "SELECT has_table_privilege('shiso_app', %s, 'DELETE')", [old_name]
    ).fetchone() == (False,)
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="keep period"):
        prune.execute(drop, [new_name])
    with pytest.raises(psycopg.errors.RaiseException):
        prune.execute(drop, ["audit_auditevent"])
    prune.execute(drop, [old_name])
    assert old_name not in partitions(prune) and new_name in partitions(prune)


def test_a_partition_starts_with_its_month_and_not_far_ahead_or_back(prune):
    create = "SELECT shiso_prune_create_partition(%s, %s)"
    with connect("shiso_migrate") as owner:
        owner.execute(create, ["monitoring_sample_average", date(2001, 2, 15)])
    assert prune.execute(
        "SELECT pg_get_expr(relpartbound, oid) FROM pg_class"
        " WHERE relname = 'monitoring_sample_average_p200102'"
    ).fetchone() == ("FOR VALUES FROM ('2001-02-01 00:00:00+00') TO ('2001-03-01 00:00:00+00')",)
    for table in ("monitoring_sample", "monitoring_sample_average"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="too far ahead"):
            prune.execute(create, [table, timezone.now().date() + timedelta(days=200)])
    # a day has its partition before it begins; averaging an old day may need its month
    today = timezone.now().date()
    prune.execute(create, ["monitoring_sample_average", today - timedelta(days=200)])
    for table, days in (("monitoring_sample", 2), ("monitoring_sample_average", 3750)):
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="too far back"):
            prune.execute(create, [table, today - timedelta(days=days)])


# ---- the runtime role stays append-only, also after the role script runs again ------------


def test_the_runtime_role_still_cannot_delete_or_update_append_only_tables(app):
    apply_roles()  # alone, on top of the rights above
    tables = APPEND_ONLY + sorted(partitions(app))
    for table in tables:
        for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
            assert app.execute(
                "SELECT has_table_privilege(%s, %s)", [table, privilege]
            ).fetchone() == (False,), f"{table}: {privilege}"
    for table in NOT_REMOVED:
        for privilege in ("DELETE", "TRUNCATE"):
            assert app.execute(
                "SELECT has_table_privilege(%s, %s)", [table, privilege]
            ).fetchone() == (False,), f"{table}: {privilege}"


# ---- a setting cannot push a keep period below what is decided ----------------------------


def test_the_audit_floor_holds_whatever_the_setting_says(prune):
    Setting.objects.filter(key="base.audit_retention_days").update(floor=1, value="1")
    refused(prune, "audit_auditevent", audit_row(364))
    delete(prune, "audit_auditevent", audit_row(366))


@pytest.mark.parametrize("value", ["0", "-5", "nonsense", ""])
def test_a_broken_setting_never_shortens_the_keep_period(prune, value):
    set_value("discovery.rescan_retention_days", value)
    for table, pk in family(0, rescan=True).items():
        refused(prune, table, pk)
    set_value("base.error_retention_days", value)
    refused(prune, "audit_servererror", error_row(0.5))
    set_value("monitoring.delivery_retention_days", value)
    refused(prune, "monitoring_delivery", delivery(0.5))


def test_even_the_schema_owner_cannot_delete_a_persons_young_audit_row():
    person, machine = audit_row(364), audit_row(2, system=True)
    record = audit_row(200, system=True, action="retention.x_pruned")
    with connect("shiso_migrate") as owner:
        refused(owner, "audit_auditevent", person)
        refused(owner, "audit_auditevent", record)
        delete(owner, "audit_auditevent", machine)
        delete(owner, "audit_auditevent", audit_row(366))


# ---- the real command, as the prune worker runs it ----------------------------------------


def run_prune(name: str, **env: str) -> subprocess.CompletedProcess[str]:
    """`manage.py prune <name>` as the runtime role with the prune password and no owner's."""
    base = {k: v for k, v in os.environ.items() if not k.startswith("SHISO_MIGRATE_")}
    base |= {
        "DJANGO_SETTINGS_MODULE": "shiso.settings",
        "SHISO_DB_USER": "shiso_app",
        "SHISO_DB_NAME": connection.settings_dict["NAME"],
        "SHISO_PRUNE_DB_PASSWORD": prune_password(),
    }
    return subprocess.run(
        [sys.executable, "manage.py", "prune", name],
        cwd=PLATFORM_DIR, env=base | env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip


def ran(name: str) -> str:
    done = run_prune(name)
    assert done.returncode == 0, done.stderr
    return done.stdout


def left(rows: dict[str, Any]) -> set[str]:
    with connect("shiso_migrate") as owner:
        return {
            table
            for table, pk in rows.items()
            if owner.execute(f"SELECT 1 FROM {table} WHERE id = %s", [pk]).fetchone()
        }


def test_the_operation_prunes_run_end_to_end_without_the_owner():
    old, young = family(460), family(100)
    old_scan, young_scan = family(31, rescan=True), family(10, rescan=True)
    for rows in (old, old_scan):  # an approval holds a re-scan
        Approval.objects.filter(pk=rows["operations_approval"]).delete()

    ran("prune_rescans")
    ran("prune_operations")

    assert left(old) == set() and left(old_scan) == set()
    assert left(young) == set(young) and left(young_scan) == set(young_scan)
    actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert {"retention.rescans_pruned", "retention.operations_pruned"} <= actions


def test_an_operation_with_a_late_result_waits_and_does_not_stop_the_others():
    old, late = family(460), family(460)
    AgentTaskResult.objects.filter(pk=late["agents_agenttaskresult"]).update(received_at=ago(5))

    ran("prune_operations")

    assert left(old) == set()
    assert left(late) == set(late)


@pytest.mark.parametrize(
    "periods",
    [
        {"discovery.rescan_retention_days": "500", "base.audit_retention_days": "365"},
        {"base.system_audit_retention_days": "3"},
        {"base.system_audit_retention_days": "500", "base.audit_retention_days": "365"},
    ],
    ids=["rescans-longest", "system-rows-shortest", "system-rows-longest"],
)
def test_no_allowed_period_makes_a_prune_fail(periods):
    for key, value in periods.items():
        services.change(make_user(f"a{uuid.uuid4().hex[:8]}"), Setting.objects.get(key=key), value)
    rescan = family(460, rescan=True)
    about: dict[str, Any] = {"target_type": "operations.operation", "target_id": "x"}
    audit_row(460, actor=None, **about)
    audit_row(4, system=True, **about)
    audit_row(460, system=True)

    for name in ("prune_operations", "prune_rescans", "prune_audit_events"):
        ran(name)

    Approval.objects.filter(pk=rescan["operations_approval"]).delete()
    ran("prune_rescans")
    kept = "discovery.rescan_retention_days" in periods
    assert left(rescan) == (set(rescan) - {"operations_approval"} if kept else set())


def test_the_history_people_wrote_goes_after_the_operation(monkeypatch):
    from fleet.operations import retention as operations

    seen = []
    monkeypatch.setattr(
        operations,
        "purge",
        lambda label, ids: seen.append(Operation.objects.filter(pk__in=ids).exists()),
    )
    family(460)
    operations.prune_operations(455)
    assert seen == [False]


def test_a_shorter_age_on_the_command_line_is_refused_with_the_reason():
    rows = family(364)
    with pytest.raises(CommandError, match="at least 365.*approvals"):
        call_command("prune", "prune_operations", "--days", "364")
    assert left(rows) == set(rows)


def test_a_scan_the_inventory_holds_and_a_settled_proposal_are_handled_end_to_end():
    from discovery.models import DriftProposal, Scan

    host = make_agent()[0].host
    _, held = history(host, age=31)
    _, settled = history(host, age=31)
    proposal = DriftProposal.objects.create(
        resource=resource(host, first=held, last=held), scan=settled, changes={},
        state=DriftProposal.State.ACCEPTED, resolved_at=ago(1),
    )  # fmt: skip

    ran("prune_rescans")

    proposal.refresh_from_db()
    assert proposal.scan is None
    assert set(Scan.objects.values_list("pk", flat=True)) == {held.pk}


def test_the_audit_error_and_output_prunes_run_end_to_end_without_the_owner():
    gone = [audit_row(456), audit_row(31, system=True)]
    kept = [audit_row(454), audit_row(29, system=True)]
    old_error, new_error = error_row(31), error_row(29)
    old_text, new_text = old_output(91), old_output(89)

    for name in ("prune_audit_events", "prune_server_errors", "prune_task_outputs"):
        ran(name)

    assert set(AuditEvent.objects.filter(pk__in=gone + kept).values_list("pk", flat=True)) == set(
        kept
    )
    assert list(ServerError.objects.values_list("pk", flat=True)) == [new_error]
    assert AgentTaskResult.objects.get(pk=old_text).output is None
    assert AgentTaskResult.objects.get(pk=new_text).output is not None
    assert old_error != new_error


def test_the_delivery_log_prune_runs_end_to_end_without_the_owner():
    delivery(31)
    young = delivery(29)

    assert "(older than 30 days): 1 deliveries" in ran("monitoring_prune_deliveries")

    assert list(Delivery.objects.values_list("pk", flat=True)) == [young]
    record = AuditEvent.objects.get(action="retention.deliveries_pruned")
    assert record.actor == system_actor() and record.detail["count"] == 1


def test_an_old_incident_goes_with_its_deliveries_as_the_runtime_role():
    delivery(1, last_seen_at=ago(456))
    kept = delivery(1, last_seen_at=ago(454))

    ran("monitoring_prune_incidents")

    assert list(Delivery.objects.values_list("pk", flat=True)) == [kept]
    assert Incident.objects.count() == 1


def test_the_partition_job_runs_without_the_owner():
    done = subprocess.run(
        [sys.executable, "manage.py", "monitoring_partitions"],
        cwd=PLATFORM_DIR,
        env={k: v for k, v in os.environ.items() if not k.startswith("SHISO_MIGRATE_")}
        | {
            "DJANGO_SETTINGS_MODULE": "shiso.settings",
            "SHISO_DB_USER": "shiso_app",
            "SHISO_DB_NAME": connection.settings_dict["NAME"],
            "SHISO_PRUNE_DB_PASSWORD": prune_password(),
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr


def test_without_the_prune_password_an_append_only_prune_refuses_and_says_so():
    row = audit_row(456)
    done = run_prune("prune_audit_events", SHISO_PRUNE_DB_PASSWORD="")
    assert done.returncode != 0 and "SHISO_PRUNE_DB_PASSWORD" in done.stderr
    assert AuditEvent.objects.filter(pk=row).exists()


# ---- one command ---------------------------------------------------------------------------


def test_the_one_command_replaces_the_prune_commands():
    assert "prune" in get_commands()
    assert not set(OLD_COMMANDS) & set(get_commands())
    declared = {j.command for j in scheduling.prune_jobs() if j.run}
    chatter = {"mail_prune_notifications", "mail_prune_leftovers"}
    assert declared == {*OLD_COMMANDS, *chatter, "source_prune_commits", "prune_mail_queue"}
    assert not list((ROOT / "scripts").glob("prune_*.sh"))


def test_an_old_declaration_still_runs_its_own_command():
    """Branches that declare `prune("name", every)` with a command of that name keep working."""
    from base.runner.prune_activities import _arguments

    old = scheduling.prune("monitoring_send_due", timedelta(seconds=60))
    assert old.run == "" and old.args == ("monitoring_send_due", False)
    assert _arguments(old) == ["monitoring_send_due"]
    new = next(j for j in scheduling.prune_jobs() if j.command == "prune_sessions")
    assert _arguments(new) == ["prune", "prune_sessions"]


# ---- the worker ----------------------------------------------------------------------------


def test_the_prune_worker_needs_the_prune_password_not_the_owners(monkeypatch, settings):
    from base.runner import prune_activities, roles

    job = next(j for j in scheduling.prune_jobs() if j.command == "prune_audit_events")
    settings.SHISO_PRUNE_SCHEDULES = True
    monkeypatch.setenv("SHISO_MIGRATE_DB_PASSWORD", "owner-sentinel")
    monkeypatch.delenv("SHISO_PRUNE_DB_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="SHISO_PRUNE_DB_PASSWORD"):
        roles.check()

    monkeypatch.setenv("SHISO_PRUNE_DB_PASSWORD", "prune-sentinel")
    monkeypatch.setenv("SHISO_RECOVERY_KEY", Fernet.generate_key().decode())  # the backup jobs'
    roles.check()
    env = roles.environment(job)
    assert env["SHISO_PRUNE_DB_PASSWORD"] == "prune-sentinel"
    assert "owner-sentinel" not in env.values()
    assert env.get("SHISO_DB_USER") == os.environ.get("SHISO_DB_USER")
    plain = prune_activities.plain_environment()
    assert not {"prune-sentinel", "owner-sentinel"} & set(plain.values())


def test_the_prune_password_may_come_from_a_file(tmp_path):
    (tmp_path / "password").write_text("from-a-file\n", encoding="utf-8")
    code = (
        "import django; django.setup()\n"
        "from base import scheduling\n"
        "from base.runner import roles\n"
        "roles.check()\n"
        "job = next(j for j in scheduling.prune_jobs() if j.role == 'prune')\n"
        "print(*roles.secrets('prune'), sorted(roles.environment(job))"
        ".count('SHISO_PRUNE_DB_PASSWORD_FILE'))\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "SHISO_PRUNE_DB_PASSWORD"} | {
        "DJANGO_SETTINGS_MODULE": "shiso.settings",
        "SHISO_PRUNE_DB_PASSWORD_FILE": str(tmp_path / "password"),
        "SHISO_RECOVERY_KEY": Fernet.generate_key().decode(),  # the backup jobs'
    }
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=PLATFORM_DIR, env=env, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1] == "from-a-file 1"


def test_no_production_service_gets_a_password_it_does_not_use():
    """Each service that runs the platform reads the shared `shiso.env` and is given its secrets as
    files, one by one. Every name of a password of this list is empty in each, so that a value in
    that file reaches none; the prune worker's two files are the exception."""
    compose = yaml.safe_load((ROOT / "deploy" / "prod" / "compose.yaml").read_text("utf-8"))
    ours = {n: s for n, s in compose["services"].items() if "SHISO_IMAGE" in s.get("image", "")}
    assert "web" in ours
    read = {n: s for n, s in ours.items() if "env_file" in s}
    names = ("SHISO_PRUNE_DB_PASSWORD", "SHISO_MIGRATE_DB_PASSWORD", "POSTGRES_PASSWORD",
             "TEMPORAL_DB_PASSWORD", "SHISO_RECOVERY_KEY")  # fmt: skip
    held = {
        (service, name)
        for service, given in read.items()
        for name in (*names, *(f"{n}_FILE" for n in names))
        if (given.get("environment") or {}).get(name) != ""
    }
    assert held == {("prune", "SHISO_PRUNE_DB_PASSWORD_FILE"), ("prune", "SHISO_RECOVERY_KEY_FILE")}
    special = {"db_prune_password", "recovery_key", "db_owner_password", "postgres_password",
               "temporal_password"}  # fmt: skip
    files = {(n, secret) for n, s in ours.items() for secret in special & set(s.get("secrets", []))}
    assert files == {("prune", "db_prune_password"), ("prune", "recovery_key"),
                     ("migrate", "db_owner_password")}  # fmt: skip
