"""An earlier stop on purpose is forgotten once the Odoo was seen running after it, also when that
is longer ago than the samples that are looked at."""

# ruff: noqa: F811
import pytest

from base.tests.authority_helpers import world as world  # noqa: F401
from monitoring.planned_stops import planned_stops
from monitoring.tests.alerts_helpers import evaluate_at, minute

from .test_planned_stops import BAD, DOWN_ALARMS, UP, Odoo

pytestmark = pytest.mark.django_db
DAY_LATER = 25 * 60


def test_started_by_hand_and_crashed_it_does_not_count_as_stopped_a_day_later(world):
    odoo = Odoo(world)
    odoo.did("stop", 0)
    odoo.samples(1, 3, BAD)
    odoo.samples(4, 6, UP)  # started on the server
    odoo.samples(7, 10, BAD)
    assert odoo.alarms() == DOWN_ALARMS
    odoo.samples(DAY_LATER, DAY_LATER + 3, BAD)
    evaluate_at(DAY_LATER + 4)
    assert planned_stops([odoo.env], minute(DAY_LATER + 4)).quiet == set()
    assert odoo.alarms() == DOWN_ALARMS


def test_a_later_stop_of_one_service_does_not_name_the_other_as_stopped(world):
    odoo = Odoo(world, "odoo-web.service", "odoo-jobs.service")
    odoo.did("stop", 0)
    odoo.samples(1, 3, BAD)
    odoo.samples(10, 12, UP)  # both started on the server
    odoo.did("stop", 20, "odoo-jobs.service")
    odoo.samples(30, 33, BAD)
    assert planned_stops([odoo.env], minute(33)).quiet == set()
    assert odoo.alarms() == DOWN_ALARMS
