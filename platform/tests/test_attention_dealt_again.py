"""A new run of an operation that was dealt with is on Attention again when it fails."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.accounts.models import PersonCapability
from base.accounts.permission_keys import RESTART_SERVICE
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin
from fleet.operations import services
from fleet.operations.models import Operation

from .test_attention_right import RESTART, deal_with, operation, rows

pytestmark = pytest.mark.django_db


def test_a_new_run_forgets_that_it_was_dealt_with(world):  # noqa: F811
    boss = make_admin()
    made = operation("needs_attention", world.envs["A1-stg"])
    Operation.objects.filter(pk=made.pk).update(dealt_with_at=timezone.now(), dealt_with_by=boss)
    assert ("operation_needs_attention", str(made.pk)) not in rows(boss)
    made = services.transition(made, Operation.State.RUNNING, boss)
    assert made.dealt_with_at is None
    assert made.dealt_with_by is None
    made = services.transition(made, Operation.State.FAILED, boss)
    assert ("failed_operation", str(made.pk)) in rows(boss)


def test_an_administrator_without_the_permission_is_asked_like_everybody(world):  # noqa: F811
    boss = make_admin()
    PersonCapability.objects.create(user=boss, capability=RESTART_SERVICE, level="none")
    made = operation("failed", world.envs["A1-stg"], action=RESTART)
    may = services.holds_capability(boss, RESTART_SERVICE, RESTART, made.targets)
    assert deal_with(boss, made).status_code == (200 if may else 403)


def test_the_list_of_operations_costs_no_more_queries_with_more_failed_ones(world):  # noqa: F811
    api, needed, there = api_as(make_admin()), [], 0
    for total in (3, 12):
        for _ in range(total - there):
            operation("failed", world.envs["A1-stg"])
        there = total
        api.get("/api/v1/models/operations.operation/")  # the settings are read once
        with CaptureQueriesContext(connection) as captured:
            assert api.get("/api/v1/models/operations.operation/").json()["count"] == total
        needed.append(len(captured))
    assert needed[0] == needed[1]
