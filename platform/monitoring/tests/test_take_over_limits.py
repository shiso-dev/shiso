"""Taking over an incident: the right is read again on the locked row, and a person with an
operations line keeps a Receive alerts of None."""

from importlib import import_module
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.db import connection

from base.accounts.models import Grant, PersonCapability, Role, RoleCapability
from base.tests.authority_helpers import world as world  # noqa: F401
from monitoring import incident_api

from .alerts_helpers import make_incident
from .test_take_over_incidents import person, take

pytestmark = pytest.mark.django_db
copy = import_module("monitoring.migrations.0015_take_over_incidents").copy


def test_a_right_that_goes_away_before_the_row_is_locked_takes_nothing(world, monkeypatch):
    user = person("dev", "developer", client=world.a)
    row = make_incident(environment=world.envs["A1-stg"], subject="one")
    original = incident_api.take_over_context
    asked: list[bool] = []

    def gone_on_the_second_question(who: object) -> object:
        if asked:
            RoleCapability.objects.filter(
                role__key="developer", capability="take_over_incidents"
            ).update(level="none")
        asked.append(True)
        return original(who)

    monkeypatch.setattr(incident_api, "take_over_context", gone_on_the_second_question)
    assert take(user, row) == 403
    row.refresh_from_db()
    assert (len(asked), row.state) == (2, "open")


def test_none_is_copied_where_one_line_is_operations(world):
    user = person("both", "developer", client=world.a)
    Grant.objects.create(user=user, role=Role.objects.get(key="operations"), client=world.b)
    PersonCapability.objects.create(user=user, capability="receive_alerts", level="none")
    copy(apps, SimpleNamespace(connection=connection))
    held = PersonCapability.objects.get(user=user, capability="take_over_incidents")
    assert held.level == "none"
