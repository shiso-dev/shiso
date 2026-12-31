"""The old address is told when an account's email address changes, and one author causes only so
many chatter emails in an hour."""

# ruff: noqa: F811  (the fixture `w` of the outgoing tests is named by many functions here)

import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction
from django.utils import timezone

from base.accounts.models import User
from base.accounts.services import create_person, system_actor, update_person
from base.audit.models import AuditEvent
from base.configuration import services as configuration
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.tests.invitations_grants_helpers import api_as, make_user
from mail import routing
from mail.models import Channel, Message, Notification, PersonSettings
from monitoring.tests.channel_helpers import (
    closed_port,
    fake_smtp,
    make_channel,
    make_message,
    mod,
    set_setting,
)
from tests import chatter_world as world
from tests.test_mail_outgoing import (  # noqa: F401  (fixtures)
    by_email,
    follow,
    mails,
    plain,
    say,
    send,
    smtp,
    w,
)
from tests.test_mail_queue import declared, mail_server, queue  # noqa: F401  (a fixture)

pytestmark = pytest.mark.django_db
NOTICE = "accounts.address_changed"
CHATTER = "mail.notification"
LIMIT = "mail.email_hourly_limit"
REACHED = "mail.email_limit_reached"
SUBJECT = "Your SHISO email address was changed"


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    forget()
    yield
    forget()


# ---- helpers ------------------------------------------------------------------------------------


def change(who: Any, person: Any, **values: str) -> int:
    answer = api_as(who).patch(f"/api/v1/models/accounts.user/{person.pk}", values, format="json")
    return int(answer.status_code)


def limit(number: int) -> None:
    set_setting(LIMIT, str(number))


def notices() -> list[Any]:
    return list(mails().filter(source=NOTICE).order_by("pk"))


def told_at() -> list[str]:
    return [row.address for row in notices()]


def chatter() -> Any:
    return mails().filter(source=CHATTER)


def went() -> None:
    mails().filter(state="queued").update(state="sent")


def held() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=REACHED).order_by("pk"))


def rows_of(message: int) -> dict[int, Notification]:
    return {row.person_id: row for row in Notification.objects.filter(message_id=message)}


def post(w: Any, author: Any = None) -> int:
    return say(author or w.ann, w.a.env)


def got(w: Any, message: int, person: Any = None) -> str:
    return str(rows_of(message)[(person or w.amy).pk].channel)


@pytest.fixture
def chat(w: Any) -> Any:
    """A mail server and amy, who chose email, following the environment."""
    mail_server(2525)
    follow(w.amy, w.a.env)
    return w


def tell_directly(w: Any, author: Any, *people: Any) -> Message:
    message = Message.objects.create(
        model="tenancy.environment", record_id=str(w.a.env.pk), kind=Message.Kind.NOTE,
        author=author, body="x",
    )  # fmt: skip
    routing.notify(message, [person.pk for person in people or (w.amy,)])
    return message


def clear_history(w: Any, record: Any) -> None:
    answer = api_as(w.admin).post(
        world.action_url(record), {"count": world.entries(record).count()}, format="json"
    )
    assert answer.status_code == 200, answer.content


def text_of(mail: EmailMessage) -> str:
    return plain(mail).replace("\r\n", "\n").rstrip("\n")


def notice_text(username: str, when: datetime, by: str) -> str:
    at = when.astimezone(UTC)
    return (
        f"The email address of the SHISO account {username} was changed on "
        f"{at.day} {at:%B %Y} at {at:%H:%M} UTC by {by}.\n\n"
        "Emails for this account now go to another address.\n\n"
        "If you did not expect this change, tell a SHISO administrator.\n\n"
        "SHISO at shiso.example.com. Replies to this email are not read."
    )


def updated_event(person: Any) -> AuditEvent:
    return AuditEvent.objects.filter(action="person.updated", target_id=str(person.pk)).latest("pk")


# ---- the old address is told --------------------------------------------------------------------


def test_the_old_address_is_told(w):
    assert change(w.admin, w.amy, email="new@example.com") == 200
    (row,) = notices()
    assert (row.address, row.priority) == ("amy@example.com", queue().ALERT)
    assert row.source_id == updated_event(w.amy).pk
    assert change(w.admin, w.admin, email="boss@example.com") == 200  # one's own
    assert told_at()[1:] == ["chatter-boss@example.com"]

    off = make_user("off")
    User.objects.filter(pk=off.pk).update(is_active=False)
    gone = make_user("gone")
    User.objects.filter(pk=gone.pk).update(is_active=False, is_archived=True)
    fresh = create_person(w.admin, "never@example.com", "never")  # not invited yet
    for person in (off, gone, fresh):
        update_person(w.admin, person, {"email": f"other-{person.username}@example.com"})
    assert told_at()[2:] == ["off@example.com", "gone@example.com", "never@example.com"]


def test_no_notice_without_a_real_change_of_an_address(w):
    nobody = make_user("noaddress")
    User.objects.filter(pk=nobody.pk).update(email="")
    assert change(w.admin, w.amy, email="AMY@example.com") == 200  # only the case
    assert change(w.admin, w.amy, first_name="Amelia") == 200
    assert change(w.admin, nobody, email="first@example.com") == 200
    assert change(w.admin, w.amy, email="not-an-address") == 400
    assert change(w.admin, w.amy, email="x@example.com", username="ann") == 400  # taken
    assert told_at() == []
    assert change(w.admin, w.amy, email="new@example.com") == 200
    assert told_at() == ["AMY@example.com"]


def test_the_notice_is_queued_in_the_transaction_of_the_change(w):
    with pytest.raises(RuntimeError), transaction.atomic():
        update_person(w.admin, w.amy, {"email": "new@example.com"})
        assert told_at() == ["amy@example.com"]
        raise RuntimeError
    assert told_at() == []
    with pytest.raises(ValidationError):
        update_person(w.admin, w.amy, {"email": "bad"})
    assert told_at() == []


def test_the_notice_text(w, smtp):
    User.objects.filter(pk=w.admin.pk).update(first_name="Anna\nMaria", last_name="Boss")
    event = AuditEvent.objects.create(
        actor_id=w.admin.pk,
        action="person.updated",
        target_type="accounts.user",
        target_id=str(w.amy.pk),
        occurred_at=datetime(2026, 12, 31, 17, 40, 59, tzinfo=UTC),
        detail={"username": "amy-now", "previous_username": "amy-then", "changed": "email"},
    )
    queue().add("old@example.com", source=NOTICE, source_id=event.pk, priority=queue().ALERT)
    PersonSettings.objects.filter(person=w.amy).update(notification=Channel.BELL)
    User.objects.filter(pk=w.amy.pk).update(is_active=False, email="new@example.com")
    (mail,) = send(smtp)
    assert smtp.messages[0]["to"] == ["old@example.com"]
    assert mail["Subject"] == SUBJECT
    assert parseaddr(str(mail["From"])) == ("SHISO", "shiso@example.com")
    assert text_of(mail) == (
        "The email address of the SHISO account amy-then was changed on 31 December 2026 at "
        "17:40 UTC by Anna Maria Boss.\n\n"
        "Emails for this account now go to another address.\n\n"
        "If you did not expect this change, tell a SHISO administrator.\n\n"
        "SHISO at shiso.example.com. Replies to this email are not read."
    )
    assert mail.get_body(("html",)) is None
    assert mails().get().state == "sent"


def test_the_notice_survives_clear_history_and_names_no_new_address(w, smtp):
    assert change(w.admin, w.amy, email="new@example.com", username="amelia") == 200
    when = updated_event(w.amy).occurred_at
    assert change(w.admin, w.amy, username="renamed-later") == 200
    clear_history(w, w.amy)
    (mail,) = send(smtp)
    assert smtp.messages[0]["to"] == ["amy@example.com"]
    assert text_of(mail) == notice_text("amy", when, "chatter-boss")
    everything = smtp.messages[0]["data"]
    assert "new@example.com" not in everything and "http" not in text_of(mail)


def test_a_notice_without_its_event_is_skipped(w, smtp):
    queue().add("old@example.com", source=NOTICE, source_id=999_999_999)
    assert send(smtp) == []
    row = mails().get()
    assert row.state == "skipped" and row.last_error != queue().NO_SOURCE


def test_every_change_tells_the_address_it_left(w, smtp):
    for address in ("b@example.com", "c@example.com", "amy@example.com", "b@example.com"):
        assert change(w.admin, w.amy, email=address) == 200
    received = send(smtp)
    old = ["amy@example.com", "b@example.com", "c@example.com", "amy@example.com"]
    assert sorted(m["To"] for m in received) == sorted(old)
    for mail in received:
        assert "@example.com" not in text_of(mail)


def test_an_administrator_who_takes_an_account_over_cannot_stop_the_notice(w, smtp):
    assert change(w.admin, w.admin, email="attacker@example.com") == 200
    clear_history(w, w.admin)
    (mail,) = send(smtp)
    assert mail["To"] == "chatter-boss@example.com" and mail["Subject"] == SUBJECT
    assert updated_event(w.admin)


def test_without_a_mail_server_the_notice_is_retried_and_given_up(w):
    set_setting("base.mail_max_attempts", "2")
    assert change(w.admin, w.amy, email="new@example.com") == 200
    (row,) = notices()
    queue().send_due()
    row.refresh_from_db()
    assert row.state == "failed"
    queue().send_due(now=row.next_attempt_at)
    row.refresh_from_db()
    assert (row.state, row.address) == ("gave_up", "amy@example.com")


def test_a_mail_server_that_comes_back_sends_the_waiting_notice(w):
    server = mail_server(closed_port())
    assert change(w.admin, w.amy, email="new@example.com") == 200
    queue().send_due()
    (row,) = notices()
    assert row.state == "failed"
    server.delete()
    with fake_smtp() as back:
        mail_server(back.port)
        queue().send_due(now=row.next_attempt_at)
        assert [m["to"] for m in back.messages] == [["amy@example.com"]]


# ---- the limit of one author --------------------------------------------------------------------


def test_the_limit_counts_what_left(chat):
    w = chat
    limit(3)
    first = post(w)
    went()
    assert api_as(w.ann).delete(world.message_url(first)).status_code == 204
    post(w)
    went()
    clear_history(w, w.a.env)
    post(w)
    fourth = post(w)
    assert got(w, fourth) == Channel.BELL and rows_of(fourth)[w.amy.pk].read_at is None
    assert chatter().count() == 3
    assert set(chatter().values_list("caused_by", flat=True)) == {w.ann.pk}


def test_each_author_has_a_limit_of_their_own(chat):
    w = chat
    limit(1)
    by_email(w.ann)
    follow(w.ann, w.a.env)
    post(w)
    assert got(w, post(w)) == Channel.BELL
    assert got(w, post(w, w.amy), w.ann) == Channel.EMAIL


@pytest.mark.parametrize(
    ("age", "counted"),
    [
        (timedelta(minutes=59), True),
        (timedelta(minutes=61), False),  # also a clock set forward
        (timedelta(minutes=-4), True),
        (timedelta(hours=-2), False),  # a clock set back: nobody stays blocked
    ],
)
def test_the_hour_of_the_limit(chat, age, counted):
    w = chat
    limit(1)
    post(w)
    chatter().update(created_at=timezone.now() - age)
    assert got(w, post(w)) == (Channel.BELL if counted else Channel.EMAIL)
    assert got(w, post(w)) == Channel.BELL


def test_deleting_unsent_emails_frees_room_and_sent_ones_stay_counted(chat):
    w = chat
    limit(2)
    unsent = post(w)
    assert api_as(w.ann).delete(world.message_url(unsent)).status_code == 204
    for _ in range(2):
        message = post(w)
        assert got(w, message) == Channel.EMAIL
        went()
        assert api_as(w.ann).delete(world.message_url(message)).status_code == 204
    assert got(w, post(w)) == Channel.BELL
    assert chatter().count() == 2


def test_a_service_account_is_limited_and_the_system_is_not(chat):
    w = chat
    limit(1)
    robot = User.objects.create(
        username="svc-robot", is_service_account=True, service_account_owner=w.admin
    )
    tell_directly(w, robot)
    second = tell_directly(w, robot)
    assert got(w, second.pk) == Channel.BELL and chatter().count() == 1
    for author in (system_actor(), None):
        for _ in range(2):
            assert got(w, tell_directly(w, author).pk) == Channel.EMAIL
    assert chatter().count() == 5


def test_the_rest_of_one_message_goes_to_the_bell(w, monkeypatch):
    mail_server(2525)
    limit(2)
    # the names run against the ids, so that "the first" cannot be taken by name
    people = [world.staff(f"reader-{letter}", w.a.client) for letter in "fedcb"]
    bell = world.staff("reader-a", w.a.client)
    for person in people:
        by_email(person)
    for person in (*people, bell):
        follow(person, w.a.env)
    woken: list[int] = []
    monkeypatch.setattr("mail.live.wake", lambda ids: woken.extend(list(ids)))
    rows = rows_of(post(w))
    emailed = {pk for pk, row in rows.items() if row.channel == Channel.EMAIL}
    assert emailed == {people[0].pk, people[1].pk}
    others = {person.pk for person in (*people[2:], bell)}
    for pk in others:
        assert (rows[pk].channel, rows[pk].read_at, rows[pk].mail) == (Channel.BELL, None, None)
    assert others <= set(woken) and not emailed & set(woken)
    assert chatter().count() == 2
    inbox = [
        api_as(person).get("/api/v1/models/mail.notification/").json()["results"][0]
        for person in (people[4], bell)
    ]
    assert inbox[0]["text"] == inbox[1]["text"]


def test_a_receiver_without_an_address_uses_no_room(w):
    mail_server(2525)
    limit(1)
    silent = world.staff("silent", w.a.client)
    later = world.staff("later", w.a.client)
    last = world.staff("last", w.a.client)
    for person in (silent, later, last):
        by_email(person)
        follow(person, w.a.env)
    User.objects.filter(pk=silent.pk).update(email="")
    message = post(w)
    assert [got(w, message, p) for p in (silent, later, last)] == [
        Channel.BELL,
        Channel.EMAIL,
        Channel.BELL,
    ]


def test_an_email_that_is_tried_again_counts_once(w):
    mail_server(closed_port())
    follow(w.amy, w.a.env)
    limit(2)
    post(w)
    queue().send_due()
    queue().send_due(now=chatter().get().next_attempt_at)
    assert chatter().get().attempts == 2
    assert got(w, post(w)) == Channel.EMAIL
    assert got(w, post(w)) == Channel.BELL


def test_alerts_and_the_notice_are_not_limited(w, smtp):
    follow(w.amy, w.a.env)
    limit(2)
    post(w, w.admin)
    assert change(w.admin, w.ann, email="new@example.com") == 200
    channel = make_channel("email", name="Ops")

    def alert() -> None:
        to = type("To", (), {"address": "ops@example.com"})()
        mod("channels.contract").kinds()["email"]().send(make_message(), channel, to)

    alert()
    assert got(w, post(w, w.admin)) == Channel.EMAIL  # they took no room
    assert got(w, post(w, w.admin)) == Channel.BELL
    # over the limit, both still leave
    assert change(w.admin, w.ann, email="newer@example.com") == 200
    alert()
    assert told_at() == ["ann@example.com", "new@example.com"]
    assert mails().filter(address="ops@example.com").count() == 2
    assert set(mails().exclude(source=CHATTER).values_list("caused_by", flat=True)) == {None}


def test_the_count_has_its_index():
    from base.mail_server.models import OutgoingMail

    found = [i for i in OutgoingMail._meta.indexes if i.fields == ["caused_by", "created_at"]]
    assert found and found[0].condition is not None


@pytest.mark.django_db(transaction=True)
def test_two_processes_share_one_limit(declared, w):
    mail_server(2525)
    limit(1)
    messages = [
        Message.objects.create(
            model="tenancy.environment",
            record_id=str(w.a.env.pk),
            kind=Message.Kind.NOTE,
            author=w.ann,
            body="x",
        )  # fmt: skip
        for _ in range(2)
    ]
    first_told, release, second_told = threading.Event(), threading.Event(), threading.Event()
    failures: list[BaseException] = []

    def work(message: Any, told: threading.Event, wait: bool) -> None:
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '20s'")
                routing.notify(message, [w.amy.pk])
                told.set()
                if wait:
                    release.wait(20)
        except BaseException as exc:
            failures.append(exc)
        finally:
            connections.close_all()

    one = threading.Thread(target=work, args=(messages[0], first_told, True))
    two = threading.Thread(target=work, args=(messages[1], second_told, False))
    try:
        one.start()
        assert first_told.wait(20), failures
        two.start()
        assert not second_told.wait(1), "the second did not wait for the first to commit"
    finally:
        release.set()
        for thread in (one, two):
            if thread.ident:
                thread.join(30)
    assert not failures and not one.is_alive() and not two.is_alive()
    assert chatter().count() == 1
    held_row = Notification.objects.get(message=messages[1])
    assert (held_row.channel, held_row.read_at) == (Channel.BELL, None)


def test_the_limit_is_recorded_once_an_hour(chat):
    w = chat
    limit(1)
    post(w)
    assert held() == []  # reached, and nothing held back
    post(w)
    post(w)
    (event,) = held()
    assert (event.actor_id, event.target_type, event.target_id) == (
        w.ann.pk,
        "accounts.user",
        str(w.ann.pk),
    )
    assert event.detail == {"limit": 1}


@pytest.mark.parametrize(("minutes", "events"), [(59, 1), (61, 2)])
def test_an_older_record_of_the_limit_is_followed_by_a_new_one(chat, minutes, events):
    w = chat
    limit(1)
    for who, ago in ((w.ann, minutes), (w.amy, 0)):  # another author's does not stand for ann's
        AuditEvent.objects.create(
            actor_id=who.pk, action=REACHED, target_type="accounts.user", target_id=str(who.pk),
            detail={"limit": 1}, occurred_at=timezone.now() - timedelta(minutes=ago),
        )  # fmt: skip
    post(w)
    assert got(w, post(w)) == Channel.BELL
    assert len([e for e in held() if e.target_id == str(w.ann.pk)]) == events


def test_a_post_that_is_rolled_back_uses_no_room(chat):
    w = chat
    limit(1)
    with pytest.raises(RuntimeError), transaction.atomic():
        post(w)
        post(w)
        assert chatter().count() == 1 and len(held()) == 1
        raise RuntimeError
    assert chatter().count() == 0 and held() == []
    assert got(w, post(w)) == Channel.EMAIL


def test_without_a_mail_server_nothing_is_counted(w):
    follow(w.amy, w.a.env)
    limit(1)
    for _ in range(3):
        assert got(w, post(w)) == Channel.BELL
    assert mails().count() == 0 and held() == []
    mail_server(2525)
    assert got(w, post(w)) == Channel.EMAIL
    assert got(w, post(w)) == Channel.BELL


# ---- the setting --------------------------------------------------------------------------------


def test_the_limit_setting(chat):
    w = chat
    row = Setting.objects.get(key=LIMIT)
    assert settings_value(LIMIT) == 500
    assert (row.type, row.minimum, row.maximum, row.ceiling, row.levels) == (
        "int",
        1,
        5000,
        100_000,
        [],
    )
    assert row.label == "Emails one person can cause in an hour, at most"
    assert row.help == (
        "Counts the emails about messages and changes that one person or service account causes "
        "within 60 minutes. Above it the others are told in SHISO only, and the audit log says so "
        "once an hour. Sign-in, invitation and security emails and monitoring alerts do not count. "
        "A higher number can use up the daily limit of your mail server."
    )
    for refused in ("0", "-1", "100001"):
        with pytest.raises(ValueError):
            configuration.change(w.admin, Setting.objects.get(key=LIMIT), refused)
    post(w)  # read at each post: the value in use now, then the new one
    configuration.change(w.admin, Setting.objects.get(key=LIMIT), "1")
    assert got(w, post(w)) == Channel.BELL
