"""Whoever does not read an operation's steps is not told the step that waits for a turn either; the
status word is for all who see the operation."""

import pytest

from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import world as world
from fleet.tests.test_plan_readers_and_enders import release_manager, url
from fleet.tests.test_read_operations import read_operation as read_operation

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("logs", ["none", "sanitized"])
def test_the_wait_is_told_to_who_reads_the_steps(world, read_operation, logs):
    _, operation, _ = read_operation
    person = api_as(release_manager(world.a, logs=logs))
    data = person.get(url(operation)).json()
    assert ("steps" in data) is (logs == "sanitized")
