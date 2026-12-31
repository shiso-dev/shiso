"""The answer of "Scan this server" names the operation, so the message can lead to it."""

import pytest

from discovery.tests.test_scan_running import admin_user, post
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_host

pytestmark = pytest.mark.django_db


def test_the_scan_answer_names_its_operation():
    answer = post(admin_user(), make_host("scanlink", enrolled=True))
    [operation] = Operation.objects.filter(action_type="host.discover")
    assert answer.json()["operation"] == str(operation.pk)
