"""The seed of `scripts/fleet_load.py`: a small one (3 servers, 2 days). These tests check that it
works, never how fast it is."""

import importlib.util
import json
import stat
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.db import connection, transaction
from django.db.models import Count, F, Min
from django.utils import timezone

from backup import answers
from backup.actions import databases
from backup.models import Backup
from base.accounts.models import User
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from discovery import rescan
from discovery.models import DriftProposal, Resource, Scan
from discovery.retention import prune_rescans, rescans
from discovery.scans import TASK_TYPES, _schema
from fleet.agents import protocol
from fleet.agents.models import Agent, AgentTask, AgentTaskResult, Host
from fleet.operations.models import Operation, OutboxEvent, ResourceFence, ResourceLease
from monitoring import evaluator, health, partitions
from monitoring.models import Delivery, Incident, ProbeSlot
from monitoring.probes import probe_list

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "fleet_load.py"
SERVERS, DAYS = 3, 2


def load() -> Any:
    spec = importlib.util.spec_from_file_location("fleet_load", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fleet_load = load()


@pytest.fixture(scope="module")
def seeded(django_db_setup: None, django_db_blocker: Any) -> Iterator[dict[str, Any]]:
    """One small seed for every test that only reads it. Raw samples and re-scans are kept for one
    day here, so that two days of them hold one that is due."""
    with django_db_blocker.unblock(), transaction.atomic():
        short = ("monitoring.raw_retention_days", "discovery.rescan_retention_days")
        assert Setting.objects.filter(key__in=short).update(value="1") == 2
        forget()
        yield fleet_load.fill(SERVERS, DAYS)
        transaction.set_rollback(True)
    forget()


# ---- the guards ----


@pytest.mark.parametrize("name", ["shiso", "shiso_prod", "test_shiso_load", "my_shiso_load", ""])
def test_any_database_not_made_for_load_tests_is_refused(name: str) -> None:
    assert "shiso_load" in fleet_load.refusal(name, 0)


def test_a_database_that_already_holds_servers_is_refused() -> None:
    assert "1 server" in fleet_load.refusal("shiso_load_restored", 1)
    assert fleet_load.refusal("shiso_load", 0) == ""
    assert fleet_load.refusal("shiso_load_500", 0) == ""


@pytest.mark.django_db
def test_the_command_writes_nothing_into_a_refused_database(tmp_path, monkeypatch) -> None:
    keys = tmp_path / "keys.json"
    monkeypatch.setattr(fleet_load, "KEYS", keys)
    before = User.objects.count()
    with pytest.raises(SystemExit, match="shiso_load"):  # a test database is called test_...
        fleet_load.seed(SERVERS, DAYS)
    assert Host.objects.count() == 0 and User.objects.count() == before
    assert not keys.exists()


def test_the_key_file_is_readable_by_its_owner_only(tmp_path, monkeypatch) -> None:
    keys = tmp_path / "keys.json"
    keys.write_text("old")
    keys.chmod(0o644)  # left by an earlier run: its rights must not live on
    monkeypatch.setattr(fleet_load, "KEYS", keys)
    fleet_load.write_keys({"agents": [], "people": []})
    assert stat.S_IMODE(keys.stat().st_mode) == 0o600
    assert json.loads(keys.read_text()) == {"agents": [], "people": []}


# ---- the product accepts the data ----


@pytest.mark.django_db
def test_every_server_has_its_environments_probed(seeded) -> None:
    agents = list(Agent.objects.all())
    assert len(agents) == SERVERS
    probes = [p["id"] for agent in agents for p in probe_list(agent)]
    slots = set(ProbeSlot.objects.values_list("probe_id", flat=True))
    assert len(probes) == len(set(probes)) == int(SERVERS * 1.5) and set(probes) == slots


@pytest.mark.django_db
def test_the_next_rescan_slot_finds_every_server(seeded) -> None:
    seconds = rescan.slot_seconds()
    end_of_next = (int(timezone.now().timestamp()) // seconds + 2) * seconds - 1
    at = datetime.fromtimestamp(end_of_next, UTC)
    assert rescan.start_rescans(at) == SERVERS


@pytest.mark.django_db
def test_the_health_tab_shows_values(seeded) -> None:
    hosts = health.for_hosts(list(Host.objects.all()))
    assert {h["status"] for h in hosts.values()} == {"healthy"}
    environments = [slot.environment for slot in ProbeSlot.objects.select_related("environment")]
    shown = health.for_environments(environments)
    assert {e["status"] for e in shown.values()} == {"healthy"}
    assert all(e["values"] for e in shown.values())


@pytest.mark.django_db
def test_the_alert_rules_open_nothing_on_a_healthy_fleet(seeded) -> None:
    before = Incident.objects.count()
    evaluator.evaluate(timezone.now())
    assert Incident.objects.count() == before


@pytest.mark.django_db
def test_the_history_is_made_of_whole_scans(seeded) -> None:
    done = rescans().annotate(targets_=Count("target_rows")).filter(state="succeeded")
    assert done.count() > SERVERS * 90  # a day has 96 slots
    assert not done.exclude(targets_=1).exists()
    by_age = list(done.order_by("created_at"))
    for op in (by_age[0], by_age[-1]):
        scan = Scan.objects.get(operation=op)
        assert (
            op.result
            and op.result["scan_id"] == scan.pk
            and op.targets == [{"type": "host", "id": scan.host_id}]
        )
        assert op.idempotency_key == (
            f"rescan:{scan.host_id}:{int(op.created_at.timestamp()) // rescan.slot_seconds()}"
        )
        tasks = AgentTask.objects.filter(operation=op)
        assert {t.type for t in tasks} == set(TASK_TYPES)
        assert {t.authority_ref for t in tasks} == {f"operation:{op.pk}"}
        for task in tasks:
            result = task.results.get(state="succeeded")
            assert protocol.schema_problem(_schema(task.type), result.output) is None
        types = {t for t, _ in op.audit_targets()}
        assert "operations.operation" in types


@pytest.mark.django_db
def test_nothing_in_the_data_starts_work_or_waits_for_it(seeded) -> None:
    over = {"succeeded", "failed", "canceled"}
    assert set(Operation.objects.values_list("state", flat=True)) == {"succeeded", "failed"} <= over
    assert not Operation.objects.filter(status="").exists()
    assert not OutboxEvent.objects.filter(delivered_at=None).exists()
    assert not ResourceLease.objects.filter(released_at=None).exists()
    assert not Delivery.objects.filter(state="queued").exists()
    assert not DriftProposal.objects.filter(state="open").exists()
    newest = {f.resource: f.generation for f in ResourceFence.objects.all()}
    assert newest and all(
        lease.generation <= newest[lease.resource] for lease in ResourceLease.objects.all()
    )


@pytest.mark.django_db
def test_each_database_has_one_backup_that_counts_and_older_ones(seeded) -> None:
    rows = Backup.objects.all()
    found = [db for slot in ProbeSlot.objects.all() for db in databases(slot.environment_id)]
    assert {row.database_id for row in rows.filter(state="captured")} == {db.pk for db in found}
    assert rows.filter(state="captured", expires_at=None).count() == len(found)
    assert rows.filter(state="expired", expires_at__isnull=False).count() == len(found) * DAYS
    assert all(answers.data_as_of(row.name) == row.data_as_of for row in rows)
    assert not rows.filter(created_at__gt=F("received_at")).exists()


@pytest.mark.django_db
def test_no_address_of_the_data_exists(seeded) -> None:
    emails = User.objects.exclude(email="").values_list("email", flat=True)
    assert emails and all(email.endswith(".invalid") for email in emails)


@pytest.mark.django_db
def test_the_keys_and_people_of_the_file_are_those_of_the_database(seeded) -> None:
    assert {a["agent"] for a in seeded["agents"]} == {str(a.pk) for a in Agent.objects.all()}
    assert len(seeded["people"]) == fleet_load.PEOPLE
    for person in seeded["people"][:2]:  # hashing a password is slow
        assert User.objects.get(username=person["username"]).check_password(person["password"])
    assert len({p["password"] for p in seeded["people"]}) == fleet_load.PEOPLE
    assert len({p["role"] for p in seeded["people"]}) > 3


# ---- the past ----


@pytest.mark.django_db
def test_past_samples_sit_in_partitions_of_their_own(seeded) -> None:
    today = timezone.now().date()
    days = partitions.existing(partitions.RAW)
    assert {today - timedelta(days=n) for n in range(DAYS + 1)} <= set(days)
    assert partitions.default_rows() == {partitions.RAW: 0, partitions.AVERAGE: 0}
    with connection.cursor() as cursor:
        for n in range(DAYS + 1):
            cursor.execute(f"SELECT count(*) FROM {days[today - timedelta(days=n)]}")
            assert cursor.fetchone()[0] > 0


@pytest.mark.django_db
def test_the_data_ends_now_and_exactly_one_day_is_due_for_pruning(seeded) -> None:
    now = timezone.now()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(DISTINCT date_trunc('hour', received_at)), max(received_at)"
            " FROM monitoring_sample WHERE received_at > now() - interval '24 hours'"
        )
        hours, newest = cursor.fetchone()
    assert hours >= 24 and now - newest < timedelta(minutes=5)
    due = partitions.Result()
    partitions.roll_up(now.date(), due, dry=True)
    assert due.lines == []  # every closed day has its averages
    partitions.drop_old(now, due, dry=True)
    assert due.lines == [f"would drop monitoring_sample_p{now.date() - timedelta(days=2):%Y%m%d}"]
    kept = int(settings_value("discovery.rescan_retention_days"))
    slots = 86400 // rescan.slot_seconds()
    assert abs(prune_rescans(kept, dry_run=True)["operations"] - SERVERS * slots) <= SERVERS
    oldest = rescans().aggregate(at=Min("created_at"))["at"]
    # the data was laid down a moment before `now`, so its edge is a moment older
    assert timedelta(days=kept) < now - oldest <= timedelta(days=kept + 1, minutes=5)


@pytest.mark.django_db
def test_every_table_has_a_row_or_a_reason(seeded) -> None:
    from tests.test_tables_that_grow import BOUNDED, GROWS, tables

    empty = set(fleet_load.empty_tables())
    assert empty - set(fleet_load.EMPTY) == set(), "fill it in fleet_load.py, or say why not"
    assert set(fleet_load.EMPTY) - empty == set(), "listed as empty, but it has rows"
    assert set(fleet_load.EMPTY) <= tables() == set(GROWS) | BOUNDED


@pytest.mark.django_db
def test_sizes_count_the_partitions_of_a_table(seeded) -> None:
    sizes = {table: (rows, size) for table, rows, size in fleet_load.sizes()}
    assert sizes["monitoring_sample"][0] > SERVERS * 1440 and sizes["monitoring_sample"][1] > 0
    assert sizes["agents_agenttaskresult"][0] == AgentTaskResult.objects.count()
    assert not any("_p20" in table for table in sizes)
    assert all(size > 0 for _, size in sizes.values())  # an empty table has its index
    assert Resource.objects.filter(state="adopted").count() >= int(SERVERS * 1.5)
