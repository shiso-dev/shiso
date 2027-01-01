"""A new run of an operation that was dealt with is on Attention again when it fails."""

import pytest
from django.utils import timezone

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from fleet.operations import services
from fleet.operations.models import Operation

from .test_attention_right import operation, rows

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
