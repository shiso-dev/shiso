"""Who masks what: a stored error loses the values of a row, a person's own words stay whole."""

from typing import Any

import pytest

from base.tests.outbox_helpers import admin_and_client as admin_and_client
from fleet.operations.dispatch import Dispatcher
from fleet.operations.models import OutboxEvent
from fleet.tests.outbox_helpers import make_operation
from mail import thread

WORDS = "Key (x)=(1) is wrong, and more"


def test_what_a_person_wrote_keeps_its_end_in_the_history():
    for words in (WORDS, "Failing row contains (a), she said"):
        assert thread._clean(words) == words
    assert thread._clean("password=hunter2 stays out") == "password=*** stays out"


@pytest.mark.django_db
def test_the_stored_error_of_a_delivery_holds_no_value_of_a_row(monkeypatch, admin_and_client):
    def fail(*args: Any) -> str:
        raise RuntimeError("DETAIL:  Failing row contains (1, zqsecret).")

    monkeypatch.setattr(Dispatcher, "_deliver", fail)
    operation = make_operation(*admin_and_client)
    Dispatcher().step()
    event = OutboxEvent.objects.get(operation=operation)
    assert event.attempts == 1
    assert event.last_error == "RuntimeError: DETAIL:  Failing row contains (***)."
