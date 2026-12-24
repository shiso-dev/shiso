"""An alert rule reads a metric by its name, and its thresholds carry their unit."""

from typing import Any

import pytest

from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401
from base.view_engine import xml_views
from base.view_engine.declarations import walk
from monitoring.models import AlertRule

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("event_type", "reads", "threshold"),
    [
        ("agent_offline", "Uptime", "0"),
        ("disk_usage_high", "", "85 %"),
        ("disk_full_forecast", "", "7 days"),
        ("endpoint_failing", "HTTP status", "399"),
    ],
)
def test_a_rule_names_its_metric_and_its_unit(users, event_type, reads, threshold):  # noqa: F811
    rule = AlertRule.objects.get(event_type=event_type)
    data = api_as(users["admin"]).get(f"/api/v1/models/monitoring.alertrule/{rule.pk}").json()
    assert data["threshold_text"] == threshold
    assert data["default_threshold_text"] == threshold
    # A computed value has no metric record, so no name: the row is left out, never the key.
    assert data["metric_label"] == reads and rule.metric not in data["metric_label"]


def test_the_form_shows_the_name_and_the_unit_not_the_key():
    form = xml_views.load().models["monitoring.AlertRule"].form
    fields: dict[str, Any] = {n.field: n for n in walk(form) if hasattr(n, "field")}
    assert fields["metric_label"].label == "Reads"
    assert fields["metric_label"].visible  # left out when there is no name
    assert "metric" not in fields and "unit" not in fields
    assert fields["threshold"].display_field == "threshold_text"
    assert fields["default_threshold"].display_field == "default_threshold_text"
