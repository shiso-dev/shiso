"""One queue for outgoing email (`base.mail_server.queue`): the queue keeps no text, the module
that asked writes the email at each attempt, and alert emails go through it."""

import ast
import logging
import threading
from collections.abc import Iterator
from datetime import timedelta
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.db import connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from base.accounts.models import User
from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.mail_server import services
from base.mail_server.models import MailServer
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from base.view_engine.data_files import load_data
from monitoring.tests.channel_helpers import (
    closed_port,
    fake_smtp,
    make_channel,
    make_incident,
    make_world,
    mod,
    set_setting,
)

PLATFORM = Path(__file__).resolve().parents[1]
PASSWORD = "queue-smtp-password"
BODY = "queue-body-nobody-stores"
SUBJECT = "queue-subject-nobody-stores"


def queue() -> Any:
    return import_module("base.mail_server.queue")


def mails() -> Any:
    return apps.get_model("mail_server", "OutgoingMail").objects


def deliveries() -> Any:
    return mod("models").Delivery.objects.filter(channel__kind="email")


def mail_server(port: int, password: str = "", **fields: Any) -> MailServer:
    values = {"name": f"out-{port}", "host": "127.0.0.1", "security": "none", **fields}
    server = MailServer.objects.create(
        port=port, from_address="shiso@example.com", timeout=3, **values
    )
    if password:
        server.user = "mailer"
        server.save()
        server.set_password(password)
    return server


class Source:
    """A module that asks for emails, as the queue sees it."""

    def __init__(self) -> None:
        self.settled: list[tuple[str, int]] = []
        self.content: dict[str, Any] = {"subject": SUBJECT, "text": BODY}
        self.skip = ""
        self.composed: list[int] = []

    def compose(self, row: Any) -> Any:
        self.composed.append(row.source_id)
        if self.skip:
            return queue().Skip(self.skip)
        return queue().Content(**self.content)

    def on_settled(self, row: Any) -> None:
        self.settled.append((row.state, row.attempts))


@pytest.fixture
def source() -> Iterator[Source]:
    found = Source()
    queue().register("test.source", found.compose, found.on_settled)
    yield found
    queue().unregister("test.source")


def add(address: str = "to@example.com", **fields: Any) -> Any:
    return queue().add(
        address, source="test.source", source_id=fields.pop("source_id", 1), **fields
    )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """`deliver` replaced: what the queue asked to send, and the answer a test chooses."""
    calls: list[dict[str, Any]] = []

    def deliver(server: Any, address: str, subject: str, body: str, headers: Any = None) -> Any:
        calls.append({"to": address, "subject": subject, "body": body, "headers": headers or {}})
        return services.Sent(ok=True)

    monkeypatch.setattr(services, "deliver", deliver)
    return calls


@pytest.fixture
def declared() -> None:
    """A test with real commits starts on an emptied database once another one has run."""
    load_data()
    forget()


def failing(monkeypatch: pytest.MonkeyPatch, error: str) -> list[str]:
    ids: list[str] = []

    def deliver(server: Any, address: str, subject: str, body: str, headers: Any = None) -> Any:
        ids.append((headers or {}).get("Message-ID", ""))
        return services.Sent(ok=False, error=error)

    monkeypatch.setattr(services, "deliver", deliver)
    return ids


def due(now: Any = None) -> int:
    return int(queue().send_due(now=now))


# ---- 1 to 3: secrets and headers --------------------------------------------------------------


@pytest.mark.django_db
def test_a_password_is_never_sent_over_plain_smtp_to_another_machine(source):
    mail_server(25, PASSWORD, host="smtp.example.com")
    add()
    due()
    row = mails().get()
    assert (row.state, row.last_error) == ("failed", "A password needs STARTTLS or SSL.")


@pytest.mark.django_db
def test_no_secret_subject_or_text_is_stored_logged_or_audited(source, caplog):
    with fake_smtp() as smtp:
        smtp.reject_auth = True  # the server echoes the password back
        mail_server(smtp.port, PASSWORD)
        add()
        with caplog.at_level(logging.DEBUG):
            due()
    assert mails().get().state == "failed"
    with connection.cursor() as cursor:
        cursor.execute("SELECT row_to_json(t)::text FROM mail_server_outgoingmail t")
        stored = "".join(row for (row,) in cursor.fetchall())
    audit = str(list(AuditEvent.objects.values()))
    for secret in (PASSWORD, BODY, SUBJECT):
        assert secret not in stored + caplog.text + audit


@pytest.mark.django_db
def test_a_reason_and_an_error_are_scrubbed_before_they_are_stored(source, monkeypatch):
    mail_server(closed_port())
    failing(monkeypatch, "refused password=hunter2 x\0y " + "z" * 400)
    add()
    due()
    error = mails().get().last_error
    assert "hunter2" not in error and "\0" not in error and len(error) <= 300


@pytest.mark.django_db
def test_a_line_break_makes_no_extra_header_and_no_extra_recipient(source):
    source.content = {
        "subject": "one\r\nBcc: x@example.com",
        "text": "t",
        "headers": {"X-Thing": "a\nBcc: y@example.com"},
    }
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        add()
        bad = add("to@example.com\r\nBcc: z@example.com", source_id=2)
        two = add("a@example.com,b@example.com", source_id=3)
        due()
    (mail,) = smtp.messages
    assert mail["to"] == ["to@example.com"]
    lines = mail["data"].split("\r\n\r\n")[0].splitlines()
    assert not [line for line in lines if line.lower().startswith("bcc")]
    assert {mails().get(pk=bad.pk).state, mails().get(pk=two.pk).state} == {"skipped"}


# ---- 5 to 7, 13: attempts ----------------------------------------------------------------------


class Died(BaseException):
    """What a killed worker looks like from inside the send."""


@committed
def test_the_attempt_is_committed_before_the_send_and_no_transaction_is_held(
    declared, source, monkeypatch
):
    seen: list[Any] = []

    def deliver(*args: Any, **kwargs: Any) -> Any:
        def other_connection() -> None:
            seen.append(list(mails().values_list("attempts", flat=True)))
            connections.close_all()

        thread = threading.Thread(target=other_connection)
        thread.start()
        thread.join()
        seen.append(connection.in_atomic_block)
        raise Died

    mail_server(2525)
    add()
    with monkeypatch.context() as patch:
        patch.setattr(services, "deliver", deliver)
        with pytest.raises(Died):
            due()
    assert seen == [[1], False]
    row = mails().get()
    assert (row.state, row.attempts) == ("queued", 1)
    assert due() == 0  # not before the retry is due
    failing(monkeypatch, "no")
    assert due(row.next_attempt_at) == 1
    assert mails().get().attempts == 2


@pytest.mark.django_db
def test_may_have_been_delivered_is_kept_and_the_retry_has_the_same_message_id(source, monkeypatch):
    mail_server(2525)
    ids = failing(monkeypatch, services.MAY_HAVE_ARRIVED)
    add()
    due()
    row = mails().get()
    assert (row.state, row.last_error) == ("failed", services.MAY_HAVE_ARRIVED)
    due(row.next_attempt_at)
    assert len(ids) == 2 and ids[0] == ids[1] == row.message_id and ids[0].startswith("<")
    add(source_id=2)
    assert len(set(mails().values_list("message_id", flat=True))) == 2


@pytest.mark.django_db
def test_retries_follow_the_setting_then_give_up_for_good(source, monkeypatch):
    set_setting("base.mail_retry_minutes", "2,7")
    set_setting("base.mail_max_attempts", "3")
    mail_server(2525)
    failing(monkeypatch, "no")
    add()
    now = timezone.now()
    gaps = []
    for _ in range(3):
        due(now)
        row = mails().get()
        if row.next_attempt_at is None:
            break
        gaps.append(round((row.next_attempt_at - now).total_seconds() / 60))
        now = row.next_attempt_at
    assert gaps == [2, 7]
    assert (row.state, row.attempts) == ("gave_up", 3) and row.stopped_at
    assert due(now + timedelta(days=30)) == 0
    assert source.settled == [("failed", 1), ("failed", 2), ("gave_up", 3)]


@pytest.mark.django_db
def test_a_stored_wait_that_is_far_too_long_does_not_stop_sending(source):
    """Older versions saved any number of minutes."""
    set_setting("base.mail_retry_minutes", "99999999999")
    assert queue().backoff(1) == timedelta(minutes=1)


@pytest.mark.django_db
def test_without_an_active_mail_server_the_row_fails_and_is_retried(source):
    add()
    due()
    row = mails().get()
    assert (row.state, row.last_error) == ("failed", services.NO_SERVER)
    assert row.next_attempt_at


@pytest.mark.django_db
def test_a_source_that_cannot_write_its_email_does_not_stop_the_queue(source, sent, caplog):
    def broken(row: Any) -> Any:
        if row.source_id == 1:
            raise RuntimeError(BODY)
        return queue().Content(subject="s", text="t")

    queue().register("test.source", broken, source.on_settled)
    mail_server(2525)
    first, second = add(), add(source_id=2)
    due()
    assert mails().get(pk=first.pk).state == "failed"
    assert mails().get(pk=second.pk).state == "sent"
    assert BODY not in caplog.text + mails().get(pk=first.pk).last_error


@pytest.mark.django_db
def test_a_send_that_raises_is_a_failed_attempt_and_the_next_row_goes(source, monkeypatch):
    def deliver(server: Any, address: str, *args: Any) -> Any:
        if address == "first@example.com":
            raise RuntimeError(PASSWORD)
        return services.Sent(ok=True)

    monkeypatch.setattr(services, "deliver", deliver)
    mail_server(2525)
    first, second = add("first@example.com"), add(source_id=2)
    due()
    row = mails().get(pk=first.pk)
    assert (row.state, row.last_error) == ("failed", services.NOT_SENT)
    assert mails().get(pk=second.pk).state == "sent"


@pytest.mark.django_db
def test_a_source_that_cannot_take_the_result_does_not_send_again(source, sent):
    def broken(row: Any) -> None:
        raise RuntimeError(BODY)

    queue().register("test.source", source.compose, broken)
    mail_server(2525)
    add(), add(source_id=2)
    due()
    assert [row.state for row in mails().all()] == ["sent", "sent"]
    assert due(timezone.now() + timedelta(days=1)) == 0 and len(sent) == 2


@pytest.mark.django_db
def test_a_row_of_a_module_that_is_not_there_is_skipped(sent):
    mail_server(2525)
    queue().add("to@example.com", source="gone.source", source_id=1)
    due()
    assert mails().get().state == "skipped" and sent == []


# ---- 11, 12: order and two workers -------------------------------------------------------------


@pytest.mark.django_db
def test_the_job_takes_alerts_first_then_by_due_time(source, sent):
    mail_server(2525)
    add(source_id=1)
    add(source_id=2)
    add(source_id=3, priority=queue().ALERT)
    due()
    assert source.composed == [3, 1, 2]


@pytest.mark.django_db
def test_a_run_takes_no_new_row_after_a_minute(source, sent, monkeypatch):
    clock = {"now": 0.0}

    def deliver(*args: Any, **kwargs: Any) -> Any:
        clock["now"] += 25
        return services.Sent(ok=True)

    monkeypatch.setattr(queue(), "monotonic", lambda: clock["now"])
    monkeypatch.setattr(services, "deliver", deliver)
    mail_server(2525)
    for number in range(5):
        add(source_id=number)
    assert due() == 3


@committed
def test_two_workers_at_once_never_take_the_same_row(declared, source):
    for number in range(20):
        add(source_id=number)
    taken: list[int] = []

    def work() -> None:
        while row := queue().claim(timezone.now()):
            taken.append(row.pk)
        connections.close_all()

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(taken) == sorted(mails().values_list("pk", flat=True))


# ---- 17: retention ----------------------------------------------------------------------------


@pytest.mark.django_db
def test_stopped_rows_are_pruned_and_waiting_ones_never(source):
    old = timezone.now() - timedelta(days=31)
    states = ("sent", "skipped", "gave_up", "queued", "failed")
    for number, state in enumerate(states):
        stopped = old if state in ("sent", "skipped", "gave_up") else None
        mails().filter(pk=add(source_id=number).pk).update(
            state=state, stopped_at=stopped, created_at=old
        )
    fresh = add(source_id=9)
    mails().filter(pk=fresh.pk).update(state="sent", stopped_at=timezone.now())
    from django.core.management import call_command

    call_command("prune", "prune_mail_queue")
    assert sorted(mails().values_list("source_id", flat=True)) == [3, 4, 9]
    assert settings_value("base.mail_queue_retention_days") == 30


def test_the_base_schedules_hold_the_two_jobs():
    jobs = {j.command: j for j in import_module("base.schedules").SCHEDULES}
    assert jobs["mail_send_queue"].every == timedelta(seconds=60)
    assert jobs["prune_mail_queue"].days == "base.mail_queue_retention_days"


# ---- alerts through the queue ------------------------------------------------------------------


@pytest.fixture
def alert() -> Any:
    ensure_roles()
    admin = make_admin("queue-admin")
    _, _, env = make_world()
    incident = make_incident(env)
    mod("dispatch").dispatch(incident, "opened")
    return admin, incident


def only_delivery() -> Any:
    return deliveries().get()


@pytest.mark.django_db
def test_an_alert_email_goes_through_the_queue_at_once_and_both_rows_say_sent(alert):
    admin, _ = alert
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        mod("delivery").send_due()
    assert [m["to"] for m in smtp.messages] == [[admin.email]]
    row, mail = only_delivery(), mails().get()
    assert (row.state, row.attempts, row.sent_at) == ("sent", 1, mail.stopped_at)
    assert (row.mail_id, mail.source, mail.source_id) == (mail.pk, "monitoring.delivery", row.pk)
    assert mail.priority == queue().ALERT


@pytest.mark.django_db
def test_after_hand_over_only_the_queue_retries_and_the_log_shows_it(alert, monkeypatch):
    set_setting("base.mail_max_attempts", "2")
    mail_server(closed_port())
    mod("delivery").send_due()
    row = only_delivery()
    assert (row.state, row.attempts) == ("failed", 1) and row.last_error and row.next_attempt_at
    assert mod("delivery").claim(row.next_attempt_at + timedelta(days=1)) is None
    due(row.next_attempt_at)
    row = only_delivery()
    assert (row.state, row.attempts, row.next_attempt_at) == ("gave_up", 2, None)
    assert mails().count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("lost", ["access", "channel", "address"])
def test_every_attempt_asks_again_whether_the_email_may_go(alert, lost):
    admin, _ = alert
    server = mail_server(closed_port())
    mod("delivery").send_due()
    row = only_delivery()
    assert row.state == "failed"
    if lost == "access":
        User.objects.filter(pk=admin.pk).update(is_active=False)
    elif lost == "channel":
        mod("models").Channel.objects.filter(kind="email").update(active=False)
        mod("delivery").send_due(now=row.next_attempt_at)  # must leave a linked row alone
        assert only_delivery().state == "failed"
    elif lost == "address":
        User.objects.filter(pk=admin.pk).update(email="")
    with fake_smtp() as smtp:
        MailServer.objects.filter(pk=server.pk).update(port=smtp.port)
        due(row.next_attempt_at)
    assert smtp.messages == []
    row = only_delivery()
    assert (row.state, row.next_attempt_at) == ("skipped", None) and row.last_error


@pytest.mark.django_db
def test_an_email_that_was_tried_waits_while_the_mail_server_is_switched_off(alert):
    server = mail_server(closed_port())
    mod("delivery").send_due()
    MailServer.objects.filter(pk=server.pk).update(active=False)
    due(only_delivery().next_attempt_at)
    row = only_delivery()
    assert (row.state, row.attempts, row.last_error) == ("failed", 2, services.NO_SERVER)
    with fake_smtp() as smtp:
        MailServer.objects.filter(pk=server.pk).update(port=smtp.port, active=True)
        due(row.next_attempt_at)
    assert len(smtp.messages) == 1 and only_delivery().state == "sent"


@pytest.mark.django_db
def test_a_retry_goes_to_the_address_the_person_has_now(alert):
    admin, _ = alert
    server = mail_server(closed_port())
    mod("delivery").send_due()
    User.objects.filter(pk=admin.pk).update(email="new@example.com")
    with fake_smtp() as smtp:
        MailServer.objects.filter(pk=server.pk).update(port=smtp.port)
        due(only_delivery().next_attempt_at)
    assert [m["to"] for m in smtp.messages] == [["new@example.com"]]
    assert mails().get().address == "new@example.com"


@pytest.mark.django_db
def test_a_delivery_waiting_at_the_upgrade_is_handed_over_with_its_count(alert):
    deliveries().update(state="failed", attempts=2, next_attempt_at=timezone.now())
    mail_server(closed_port())
    mod("delivery").send_due()
    assert (only_delivery().attempts, mails().get().attempts) == (3, 3)


@committed
def test_the_job_running_between_hand_over_and_attempt_sends_nothing(declared, monkeypatch):
    ensure_roles()
    admin = make_admin("between-admin")
    mod("models").Channel.objects.get_or_create(kind="email", defaults={"name": "Email"})
    mod("dispatch").dispatch(make_incident(make_world()[2]), "opened")
    attempt = queue().attempt
    others: list[int] = []

    def slow(row: Any, *args: Any, **kwargs: Any) -> Any:
        def other_worker() -> None:
            others.append(queue().send_due())
            others.append(mod("delivery").send_due())
            connections.close_all()

        thread = threading.Thread(target=other_worker)
        thread.start()
        thread.join()
        return attempt(row, *args, **kwargs)

    monkeypatch.setattr(queue(), "attempt", slow)
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        mod("delivery").send_due()
    assert others == [0, 0]
    assert [m["to"] for m in smtp.messages] == [[admin.email]]
    assert only_delivery().state == "sent"


@pytest.mark.django_db
def test_a_delivery_is_handed_over_only_once(alert):
    mail_server(2525)
    row = only_delivery()
    hand_over = import_module("monitoring.channels.email").hand_over
    first = hand_over(row.pk, "to@example.com")
    with pytest.raises(mod("models").Delivery.DoesNotExist):
        hand_over(row.pk, "to@example.com")
    assert [m.pk for m in mails().all()] == [first.pk] == [only_delivery().mail_id]


@pytest.mark.django_db
def test_a_delivery_keeps_its_facts_when_its_email_row_is_pruned(alert):
    with fake_smtp() as smtp:
        mail_server(smtp.port)
        mod("delivery").send_due()
    mails().all().delete()
    row = only_delivery()
    assert (row.state, row.attempts, row.mail_id) == ("sent", 1, None) and row.sent_at


@pytest.mark.django_db
def test_a_direct_send_without_a_delivery_is_tried_once_and_never_again():
    mail_server(closed_port())
    recipient = type("R", (), {"address": "ops@example.com"})()
    from monitoring.tests.channel_helpers import make_message

    result = (
        mod("channels.contract")
        .kinds()["email"]()
        .send(make_message(), make_channel("email", "Direct"), recipient)
    )
    assert not result.ok and result.error
    row = mails().get()
    assert (row.state, row.attempts, row.source) == ("gave_up", 1, "")
    assert due(timezone.now() + timedelta(days=1)) == 0


# ---- 14: the settings ---------------------------------------------------------------------------

MOVED = (
    ("monitoring.delivery_retry_minutes", "base.mail_retry_minutes", "3,9"),
    ("monitoring.delivery_max_attempts", "base.mail_max_attempts", "7"),
)


@pytest.mark.django_db
def test_the_two_settings_keep_their_values_and_going_back_restores_them():
    migration = import_module("monitoring.migrations.0012_mail_queue")
    Setting.objects.filter(key__in=[new for _, new, _ in MOVED]).delete()
    for old, _, value in MOVED:
        Setting.objects.create(key=old, label="x", type="text", value=value)
    migration.to_base(apps, None)
    assert [Setting.objects.get(key=new).value for _, new, _ in MOVED] == ["3,9", "7"]
    assert not Setting.objects.filter(key__in=[old for old, _, _ in MOVED]).exists()
    migration.to_monitoring(apps, None)
    forget()
    assert [Setting.objects.get(key=old).value for old, _, _ in MOVED] == ["3,9", "7"]


@committed
def test_back_and_forward_with_real_migrations_keeps_the_values(declared):
    for _, new, value in MOVED:
        Setting.objects.filter(key=new).update(value=value)
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate([("monitoring", "0011_incident_worst")])
        assert [Setting.objects.get(key=old).value for old, _, _ in MOVED] == ["3,9", "7"]
        load_data()  # as every `migrate` does: the new keys are declared again
        MigrationExecutor(connection).migrate(leaves)
        assert [Setting.objects.get(key=new).value for _, new, _ in MOVED] == ["3,9", "7"]
        assert not Setting.objects.filter(key__in=[old for old, _, _ in MOVED]).exists()
    finally:
        MigrationExecutor(connection).migrate(leaves)


def test_the_old_keys_are_gone_everywhere():
    for path in PLATFORM.rglob("*"):
        if path.suffix in (".py", ".xml") and not {"tests", "migrations"} & set(path.parts):
            text = path.read_text(encoding="utf-8")
            for old, _, _ in MOVED:
                assert old not in text, path


def test_only_the_queue_and_send_test_send_email():
    """One way per concern: a call of `deliver` anywhere else is a second way."""
    found = set()
    for path in PLATFORM.rglob("*.py"):
        if "tests" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.FunctionDef):
                continue
            for call in ast.walk(node):
                if isinstance(call, ast.Call):
                    name = getattr(call.func, "attr", getattr(call.func, "id", ""))
                    if name in ("deliver", "send_mail"):
                        found.add((path.name, node.name))
    assert found == {("services.py", "send_test"), ("queue.py", "_send")}
