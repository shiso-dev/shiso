"""M06-2, written by the builder: a fourth probe is refused with a reason; an old row reads a
metric added later as NULL; the size job's audit actor."""

import pytest
from django.apps import apps
from django.core.management import call_command
from django.utils import timezone

from base.accounts.services import is_system_actor
from base.audit.models import AuditEvent
from base.configuration import values
from base.configuration.models import Setting
from base.tests.authority_helpers import world as world
from monitoring import catalogue, database_size, probes
from monitoring.models.metric import SubjectKind

from .monitoring_helpers import at, host_position, put, query, rows, run_partitions

pytestmark = pytest.mark.django_db


def test_a_fourth_probe_is_refused_with_a_reason_and_the_first_three_keep_their_slots(world):
    env = world.envs["A1-stg"]
    assert [probes.slot_for(env.pk, f"p{i}") for i in range(3)] == [0, 1, 2]
    with pytest.raises(probes.SlotsFull, match="already has 3 probes"):
        probes.slot_for(env.pk, "p3")
    assert probes.slot_for(env.pk, "p1") == 1  # asking again changes nothing


def test_an_old_row_reads_a_metric_added_later_as_null():
    metric = apps.get_model("monitoring", "Metric")
    put(timezone.now().replace(second=0, microsecond=0), [1.0, 2.0])
    last = max(catalogue.positions(SubjectKind.HOST).values())
    added = metric.objects.create(
        key="host.gpu_permille", label="GPU", subject_kind=SubjectKind.HOST, position=last + 1
    )
    run_partitions(timezone.now())
    (row,) = [r for r in rows() if r["subject_kind"] == 1]
    assert at(row["v"], added.position) is None and at(row["v"], host_position("cpu_permille")) == 1
    assert len(row["v"]) == 2  # no rewrite: the row is as it was


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("turn", ["first", "second"])
def test_measurements_that_a_test_commits_do_not_reach_the_next_test(turn):
    assert rows() == []
    put(timezone.now(), [1.0])


def test_the_size_watch_records_as_the_system_actor_when_the_size_is_over_the_limit():
    Setting.objects.filter(key="monitoring.database_size_limit_mb").update(value="1")
    values.forget()
    run_partitions(timezone.now())
    try:
        call_command("monitoring_database_size")
    finally:
        values.forget()  # the setting cache outlives the test's rolled-back change
    event = AuditEvent.objects.get(action=database_size.AUDIT_ACTION)
    assert event.actor is not None and is_system_actor(event.actor)
    assert event.detail["limit"] == 1024 * 1024 and event.detail["bytes"] > 1024 * 1024


def test_the_size_watch_says_nothing_to_the_audit_log_while_all_is_well():
    run_partitions(timezone.now())
    call_command("monitoring_database_size")
    assert not AuditEvent.objects.filter(action=database_size.AUDIT_ACTION).exists()
    assert query("SELECT count(*) FROM monitoring_sample WHERE subject_kind = 3")[0][0] == 1
