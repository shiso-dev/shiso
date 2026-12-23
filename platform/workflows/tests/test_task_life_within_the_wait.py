"""A task of an agent never lives longer than SHISO waits for it: the hard limit of the setting
stays below the wait of one step with its retries."""

from datetime import timedelta

import pytest

from base.configuration.models import Setting
from workflows.operation import AGENT_RETRY, AGENT_STEP_TIMEOUT


@pytest.mark.django_db
def test_the_longest_task_life_ends_before_shiso_gives_up():
    longest = Setting.objects.get(key="fleet.task_ttl_seconds").ceiling
    assert longest is not None
    assert timedelta(seconds=longest) < AGENT_STEP_TIMEOUT * AGENT_RETRY.maximum_attempts
