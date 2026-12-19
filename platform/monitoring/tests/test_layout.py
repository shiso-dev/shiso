"""M06-2 (e): the layout. The catalogue (`monitoring.Metric`: `key`, `position`) must agree with
the order of the names in sample.json for layout 1, and a probe slot is never reused."""

import pytest
from django.apps import apps
from django.db import IntegrityError, transaction

from base.tests.authority_helpers import world as world

from .monitoring_helpers import HOST_NAMES, PROBE_NAMES, probe_slot

pytestmark = pytest.mark.django_db


def test_sample_json_has_21_host_names_and_8_probe_names():
    assert len(HOST_NAMES) == 21 and len(PROBE_NAMES) == 8 and len(set(HOST_NAMES)) == 21


def test_the_catalogue_positions_of_the_host_metrics_are_the_order_in_sample_json():
    metric = apps.get_model("monitoring", "Metric")
    got = {m.key: m.position for m in metric.objects.filter(key__startswith="host.")}
    assert got == {f"host.{name}": i for i, name in enumerate(HOST_NAMES)}


def test_the_catalogue_knows_every_probe_metric_once_and_the_database_size():
    metric = apps.get_model("monitoring", "Metric")
    keys = list(metric.objects.values_list("key", flat=True))
    for name in PROBE_NAMES:
        assert len([k for k in keys if k == name or k.endswith(f".{name}")]) == 1, name
    assert "platform.database_bytes" in keys


def test_a_probe_slot_is_never_reused_for_another_probe_id(world):
    env = world.envs["A1-stg"]
    probe_slot(env, "web1", 0)
    probe_slot(env, "web2", 1)
    with pytest.raises(IntegrityError), transaction.atomic():
        probe_slot(env, "other", 0)  # the slot is taken
    with pytest.raises(IntegrityError), transaction.atomic():
        probe_slot(env, "web1", 2)  # the id already has its slot
    probe_slot(world.envs["B1-stg"], "web1", 0)  # another environment has its own slots
