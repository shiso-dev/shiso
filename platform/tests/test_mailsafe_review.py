"""A look-alike letter is another address, and an email that is being sent stays in the count."""

# ruff: noqa: F811  (the fixtures `w` and `chat` are named by the functions here)

from typing import Any

import pytest

from base.accounts.models import User
from base.accounts.services import update_person
from base.tests.invitations_grants_helpers import api_as
from mail.models import Channel
from tests import chatter_world as world
from tests.test_mail_outgoing import w  # noqa: F401  (a fixture)
from tests.test_mail_queue import queue
from tests.test_mailsafe import chat, chatter, got, limit, post, told_at  # noqa: F401

pytestmark = pytest.mark.django_db


# the Kelvin sign and the long s: `casefold` reads them as a plain "k" and "s"
@pytest.mark.parametrize("alike", ["mi\u212ae.s@example.com", "mike.\u017f@example.com"])
def test_a_look_alike_address_does_not_hide_a_change(w: Any, alike: str) -> None:
    update_person(w.admin, w.amy, {"email": "mike.s@example.com"})
    before = len(told_at())
    for address in (alike, "thief@example.com"):
        update_person(w.admin, w.amy, {"email": address})
    assert told_at()[before:][0] == "mike.s@example.com"


def test_a_new_name_tells_no_address(w: Any) -> None:
    User.objects.filter(pk=w.amy.pk).update(email="jos\u00e9@example.com")
    before = len(told_at())
    update_person(w.admin, w.amy, {"first_name": "Amy"})
    assert len(told_at()) == before


def test_an_email_being_sent_survives_the_deletion_and_stays_counted(chat: Any) -> None:
    limit(1)
    message = post(chat)
    chatter().update(attempts=1)  # a worker has taken it; it is still "queued"
    assert api_as(chat.ann).delete(world.message_url(message)).status_code == 204
    row = chatter().get()
    assert got(chat, post(chat)) == Channel.BELL
    queue().send_due()
    row.refresh_from_db()
    assert row.state == "skipped"
