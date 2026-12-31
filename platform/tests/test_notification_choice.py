"""CH6 rules 22 to 25: a person chooses in Preferences how to be told, `/api/v1/mail/preferences`.
Only their own choice: the address names no person."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from base.tests.invitations_grants_helpers import api_as
from base.tracking import track
from mail.models import Channel, Notification, PersonSettings
from tests.test_mail_outgoing import mails, say, tell, w  # noqa: F401  (a fixture)
from tests.test_mail_queue import mail_server

URL = "/api/v1/mail/preferences"
NO_ADDRESS = (
    "Your account has no email address, so SHISO cannot email you. Ask an administrator to add one."
)
pytestmark = pytest.mark.django_db


@pytest.fixture
def person(w: Any) -> Any:  # noqa: F811
    PersonSettings.objects.all().delete()
    return w.amy


def remove_address(person: Any) -> None:
    person.email = ""
    person.save(update_fields=["email"])
    track(person, person)


def read(who: Any) -> dict[str, Any]:
    response = api_as(who).get(URL)
    assert response.status_code == 200, response.content
    return dict(response.json())


def choose(who: Any, value: str, **extra: Any) -> Any:
    return api_as(who).patch(URL, {"notification": value, **extra}, format="json")


def unread(who: Any) -> int:
    return Notification.objects.filter(person=who, channel=Channel.BELL, read_at=None).count()


def test_without_a_choice_a_person_is_told_in_shiso(person: Any) -> None:
    assert read(person) == {
        "notification": "bell",
        "has_email": True,
        "can_send": False,
        "note": "Emails go to amy@example.com.",
    }


def test_by_email_new_notifications_leave_the_bell_and_earlier_ones_stay(
    w: Any,  # noqa: F811
    person: Any,
) -> None:
    mail_server(2525)
    tell(w, "before")
    assert unread(person) == 1 and mails().count() == 0
    response = choose(person, "email")
    assert response.status_code == 200, response.content
    assert response.json()["notification"] == "email"
    say(w.ann, w.a.env, "after")
    assert unread(person) == 1
    assert mails().filter(address=person.email).count() == 1
    assert choose(person, "bell").json()["notification"] == "bell"
    say(w.ann, w.a.env, "back")
    assert unread(person) == 2 and mails().filter(address=person.email).count() == 1


@pytest.mark.parametrize("active", [None, False, True])
def test_the_page_learns_whether_email_can_be_sent_and_saves_either_way(
    person: Any, active: bool | None
) -> None:
    if active is not None:
        mail_server(2525, active=active)
    response = choose(person, "email")
    assert response.status_code == 200, response.content
    assert response.json() == {
        "notification": "email",
        "has_email": True,
        "can_send": bool(active),
        "note": f"Emails go to {person.email}.",
    }


def test_without_an_email_address_by_email_is_refused_with_the_reason(person: Any) -> None:
    remove_address(person)
    assert read(person)["has_email"] is False
    response = choose(person, "email")
    assert response.status_code == 400
    assert NO_ADDRESS in str(response.json())
    assert read(person)["note"] == NO_ADDRESS
    assert read(person)["notification"] == "bell"
    assert choose(person, "bell").status_code == 200


def test_an_address_removed_later_brings_the_notifications_back_to_the_bell(
    w: Any,  # noqa: F811
    person: Any,
) -> None:
    mail_server(2525)  # so the bell is chosen for the address, not for want of a server
    assert choose(person, "email").status_code == 200
    remove_address(person)
    assert read(person)["notification"] == "bell"
    tell(w)
    assert unread(person) == 1
    assert not mails().filter(address="").exists()


def test_nobody_reads_or_changes_another_persons_choice(
    w: Any,  # noqa: F811
    person: Any,
) -> None:
    assert choose(person, "email").status_code == 200
    assert read(w.admin)["notification"] == "bell"
    assert person.email not in str(read(w.admin))
    assert choose(w.admin, "bell", person=person.pk, user=person.pk).status_code == 200
    assert read(person)["notification"] == "email"


def test_an_unknown_choice_and_a_person_not_signed_in_are_refused(person: Any) -> None:
    assert choose(person, "pigeon").status_code == 400
    assert APIClient().get(URL).status_code == 403
    assert APIClient().patch(URL, {"notification": "email"}, format="json").status_code == 403
    assert not PersonSettings.objects.exists()
