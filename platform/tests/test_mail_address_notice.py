"""When an administrator changes a person's email address, that person is told in SHISO, and
nothing else of their own account opens to them."""

from typing import Any

import pytest

from base.tests.invitations_grants_helpers import api_as
from base.tracking import track
from mail.models import Channel, Message, Notification
from tests.test_mail_outgoing import by_email, mails, w  # noqa: F401  (a fixture)
from tests.test_mail_queue import mail_server

INBOX = "/api/v1/models/mail.notification/"
pytestmark = pytest.mark.django_db


def change(who: Any, person: Any, **values: str) -> None:
    answer = api_as(who).patch(f"/api/v1/models/accounts.user/{person.pk}", values, format="json")
    assert answer.status_code == 200, answer.content


def inbox(who: Any) -> list[dict[str, Any]]:
    answer = api_as(who).get(INBOX)
    assert answer.status_code == 200, answer.content
    return list(answer.json()["results"])


def test_the_person_is_told_without_either_address(w: Any) -> None:  # noqa: F811
    mail_server(2525)  # by email or not, this one stays in SHISO: the new address may be wrong
    by_email(w.amy)
    change(w.admin, w.amy, email="new@example.com")
    (row,) = inbox(w.amy)
    assert (row["author"], row["text"]) == ("chatter-boss", "Changed your email address.")
    assert (row["record"], row["href"]) == ("Your account", "/preferences")
    assert "@example.com" not in str(row)
    assert Notification.objects.get(person=w.amy).channel == Channel.BELL
    assert mails().count() == 0


def test_a_change_of_ones_own_and_a_change_of_a_name_tell_nobody(w: Any) -> None:  # noqa: F811
    change(w.admin, w.admin, email="me@example.com")
    change(w.admin, w.amy, first_name="Amelia")
    assert not Notification.objects.filter(person__in=[w.admin, w.amy]).exists()


def test_nothing_else_of_ones_own_account_is_shown(w: Any) -> None:  # noqa: F811
    change(w.admin, w.amy, first_name="Amelia")
    renamed = Message.objects.filter(model="accounts.user", record_id=str(w.amy.pk)).latest("pk")
    note = Message.objects.create(
        model="accounts.user", record_id=str(w.amy.pk), kind="note", author=w.admin, body="secret"
    )
    for message in (renamed, note):
        Notification.objects.create(message=message, person=w.amy, channel=Channel.BELL)
    assert inbox(w.amy) == []
    w.amy.refresh_from_db()
    w.amy.email = "other@example.com"
    w.amy.save(update_fields=["email"])
    track(w.amy, w.admin)
    assert [row["text"] for row in inbox(w.amy)] == ["Changed your email address."]
