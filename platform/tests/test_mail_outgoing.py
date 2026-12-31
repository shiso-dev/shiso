"""Emails from the chatter: who gets one, what it holds and calls itself, the files, what removes
an unsent one and what comes back to the bell. Sent for real to a local test server."""

import email
import re
import uuid
from collections.abc import Iterator
from email.message import EmailMessage
from email.policy import default as email_policy
from email.utils import parseaddr
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.test import Client as Browser

from base.accounts.models import Grant
from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.configuration.values import forget
from base.tenancy.models import Environment, Project
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.m02_world import ensure_roles
from base.tests.mfa_helpers import add_totp, clock, code_at
from fleet.operations import services
from fleet.tests.outbox_helpers import make_operation
from mail import clear_history, followers, routing
from mail.models import Channel, Message, Notification, PersonSettings
from monitoring.tests.alerts_helpers import make_incident
from monitoring.tests.channel_helpers import closed_port, fake_smtp, set_setting
from tests import chatter_world as world
from tests.test_mail_queue import mail_server

LINKED_NAME = "Client a"  # a linked record the pages do not show beside the environment's name
ENV = "Environment: Project a / Env a"  # its kind, then as the bell and the inbox name it
NO_REPLY = "To answer, open the record in SHISO. Replies to this email are not read."
pytestmark = pytest.mark.django_db


def queue() -> Any:
    return import_module("base.mail_server.queue")


def mails() -> Any:
    return apps.get_model("mail_server", "OutgoingMail").objects


@pytest.fixture
def w(settings: Any, tmp_path: Any) -> Any:
    settings.MEDIA_ROOT = str(tmp_path)
    settings.SHISO_BASE_URL = "https://shiso.example.com"
    ensure_roles()
    made = world.build()
    for person in (made.amy, made.ann, made.admin):
        person.email = f"{person.username}@example.com"
        person.save(update_fields=["email"])
    by_email(made.amy)
    return made


@pytest.fixture
def smtp(w: Any) -> Iterator[Any]:
    with fake_smtp() as server:
        mail_server(server.port)
        yield server


def by_email(person: Any) -> None:
    PersonSettings.objects.update_or_create(person=person, defaults={"notification": Channel.EMAIL})


def follow(person: Any, record: Any) -> None:
    followers.follow(record._meta.label_lower, str(record.pk), person)


def say(author: Any, record: Any, body: str = "hello", **extra: Any) -> int:
    response = world.post(author, record, body, **extra)
    assert response.status_code == 201, response.content
    return int(response.data["id"])


def tell(w: Any, body: str = "hello", **extra: Any) -> int:
    """Ann writes on the environment amy follows."""
    follow(w.amy, w.a.env)
    return say(w.ann, w.a.env, body, **extra)


def send(smtp: Any) -> list[EmailMessage]:
    queue().send_due()
    return [
        email.message_from_bytes(m["data"].encode(), policy=email_policy) for m in smtp.messages
    ]


def part(mail: EmailMessage, kind: str) -> str:
    found: Any = mail.get_body((kind,))
    return str(found.get_content())


def plain(mail: EmailMessage) -> str:
    return part(mail, "plain")


def html(mail: EmailMessage) -> str:
    return part(mail, "html")


def files(mail: EmailMessage) -> dict[str, Any]:
    return {str(p.get_filename()): p.get_payload(decode=True) for p in mail.iter_attachments()}


# ---- 22 to 26: one email, two parts, headers ----------------------------------------------------


def test_each_person_who_chose_email_gets_one_email_and_nobody_else(w, smtp):
    by_email(w.ann)  # the author
    by_email(w.admin)
    follow(w.amy, w.a.env)
    follow(w.admin, w.a.env)
    say(w.ann, w.a.env, "one for two")
    received = send(smtp)
    assert sorted(m["To"] for m in received) == ["amy@example.com", "chatter-boss@example.com"]
    for row in smtp.messages:
        assert len(row["to"]) == 1
    assert all(m["Cc"] is None and m["Bcc"] is None for m in received)


def test_a_person_who_chose_in_shiso_gets_no_email(w, smtp):
    PersonSettings.objects.filter(person=w.amy).update(notification=Channel.BELL)
    tell(w)
    assert send(smtp) == [] and mails().count() == 0


def test_a_post_that_is_rolled_back_leaves_no_email(w):
    mail_server(2525)
    follow(w.amy, w.a.env)
    with pytest.raises(RuntimeError), transaction.atomic():
        say(w.ann, w.a.env)
        assert mails().count() == 1
        raise RuntimeError
    assert mails().count() == 0 and Message.objects.filter(kind="message").count() == 0


def test_the_email_counts_as_read_when_it_is_queued(w):
    mail_server(2525)
    tell(w)
    row = Notification.objects.get(person=w.amy)
    assert row.read_at is not None and row.mail == mails().get()


def test_text_and_html_with_author_record_text_and_link(w, smtp):
    tell(w, "Disk is <full> & slow\nsecond line")
    (mail,) = send(smtp)
    link = f"https://shiso.example.com/environments/{w.a.env.pk}"
    for part in (plain(mail), html(mail)):
        assert "ann" in part and ENV in part and link in part
        assert LINKED_NAME not in part
    assert "Disk is <full> & slow" in plain(mail)
    assert "Disk is &lt;full&gt; &amp; slow" in html(mail) and "<full>" not in html(mail)
    assert mail["Subject"] == ENV


def test_tracked_values_are_never_in_an_email(w, smtp):
    by_email(w.ann)
    follow(w.ann, w.a.env)
    message = Message.objects.create(
        model="tenancy.environment", record_id=str(w.a.env.pk), kind=Message.Kind.TRACKING,
        body="raw_field_name old-value new-value",
    )  # fmt: skip
    routing.notify(message, [w.ann.pk])
    (mail,) = send(smtp)
    for part in (plain(mail), html(mail), mail["Subject"]):
        assert "raw_field_name" not in part and "old-value" not in part
    assert f"System changed {ENV}" in plain(mail)
    assert "Open the record to see what changed." in plain(mail)
    assert parseaddr(str(mail["From"])) == ("SHISO", "shiso@example.com")


def test_the_headers_keep_a_record_together_and_holiday_replies_away(w, smtp):
    tell(w, "first")
    say(w.ann, w.a.env, "second")
    first, second = send(smtp)
    assert first["Message-ID"] != second["Message-ID"]
    thread = first["In-Reply-To"]
    assert thread == first["References"] == second["In-Reply-To"] == second["References"]
    assert thread.endswith("@shiso.example.com>") and str(w.a.env.pk) not in thread.split("@")[1]
    assert first["Auto-Submitted"] == "auto-generated"
    assert first["X-Auto-Response-Suppress"] == "All"
    assert parseaddr(str(first["From"])) == ("ann (SHISO)", "shiso@example.com")
    assert smtp.messages[0]["from"] == "shiso@example.com"  # the envelope stays the address


def test_two_environments_of_one_name_give_two_subjects(w, smtp):
    by_email(w.admin)
    for made in (w.a, w.b):
        type(made.env).objects.filter(pk=made.env.pk).update(name="Production")
        say(w.ann if made is w.a else w.bob, made.env, "x", mentions=[w.admin.pk])
    assert sorted(m["Subject"] for m in send(smtp)) == [
        "Environment: Project a / Production",
        "Environment: Project b / Production",
    ]


def test_an_operation_is_named_by_its_title_and_never_by_its_key(w, smtp):
    by_email(w.admin)
    operation = make_operation(w.admin, w.a.client)
    message = Message.objects.create(
        model="operations.operation", record_id=str(operation.pk), kind="message",
        author=w.ann, body="x",
    )  # fmt: skip
    routing.notify(message, [w.admin.pk])
    (mail,) = send(smtp)
    assert LINKED_NAME in mail["Subject"]  # the title names what the operation acts on
    for said in (mail["Subject"], plain(mail).split("Open in SHISO")[0]):
        assert str(operation.pk) not in said


def test_an_operation_and_an_incident_name_the_project_of_their_environment(w, smtp):
    by_email(w.admin)
    reader = make_admin("bell")  # told in SHISO
    records = []
    for client in ("a", "b"):
        project = Project.objects.get(name=f"Project {client}")
        env = Environment.objects.create(
            client=project.client, project=project, name="Production", kind="production"
        )
        operation, _ = services.create_operation(
            w.admin, action_type="noop.echo", action_version=1,
            targets=[{"type": "environment", "id": env.pk}],
            arguments={"message": "hi"}, idempotency_key=uuid.uuid4().hex,
        )  # fmt: skip
        incident = make_incident(environment=env, subject="Production")
        records += [("operations.operation", operation.pk, project.name),
                    ("monitoring.incident", incident.pk, project.name)]  # fmt: skip
    for model, pk, _ in records:
        message = Message.objects.create(
            model=model, record_id=str(pk), kind="message", author=w.ann, body="Now?"
        )
        routing.notify(message, [w.admin.pk, reader.pk])
    sent = [mail for mail in send(smtp) if w.admin.email in str(mail["To"])]
    rows = api_as(reader).get("/api/v1/models/mail.notification/").json()["results"]
    bell = {(row["record_context"], row["record"], row["record_type"]) for row in rows}
    assert len(sent) == len(bell) == 4
    subjects = sorted(mail["Subject"] for mail in sent)
    first_lines = sorted(plain(mail).splitlines()[0] for mail in sent)
    for said in (subjects, first_lines):
        assert len(set(said)) == 4
        assert [sum(name in line for line in said) for name in ("Project a", "Project b")] == [2, 2]
    assert sorted(context for context, _, _ in bell) == ["Project a"] * 2 + ["Project b"] * 2


@pytest.mark.parametrize("stored", ["Env a", "Project a / Env a"])
def test_an_incident_says_what_is_wrong_and_names_its_project_once(w, smtp, stored):
    found = [
        make_incident(environment=w.a.env, subject=stored, event_type=kind)
        for kind in ("service_down", "endpoint_failing")
    ]
    by_email(w.admin)
    reader = make_admin("bell")  # told in SHISO
    for incident in found:
        message = Message.objects.create(
            model="monitoring.incident", record_id=str(incident.pk), kind="message",
            author=w.ann, body="x",
        )  # fmt: skip
        routing.notify(message, [w.admin.pk, reader.pk])
    api = api_as(reader)
    titles = [f"{incident.rule.label} on Env a" for incident in found]
    for incident, title in zip(found, titles, strict=True):
        response = api.get(f"/api/v1/models/monitoring.incident/{incident.pk}")
        assert response.status_code == 200, response.content
        shown = response.json()
        assert (shown["title"], shown["project_name"]) == (title, "Project a")
    rows = api.get("/api/v1/models/mail.notification/").json()["results"]
    assert sorted((row["record_context"], row["record"]) for row in rows) == sorted(
        ("Project a", title) for title in titles
    )
    sent = [mail for mail in send(smtp) if w.admin.email in str(mail["To"])]
    assert sorted(mail["Subject"] for mail in sent) == sorted(
        f"Incident: Project a / {title}" for title in titles
    )
    assert api.get("/api/v1/views/incidents").json()["form"]["title"] == "title"


@pytest.mark.parametrize("view, field", [("incidents", "subject"), ("operations", "summary")])
def test_a_list_names_a_record_with_its_project_as_its_page_does(w, view, field):
    columns = api_as(w.admin).get(f"/api/v1/views/{view}").json()["list"]["children"]
    assert {node["field"]: node["context"] for node in columns}[field] == "project_name"


def test_the_inbox_shows_the_kind_of_record(w):
    columns = api_as(w.admin).get("/api/v1/views/inbox").json()["list"]["children"]
    assert {node["field"]: node["optional"] for node in columns}["record_type"] != "hide"


@pytest.mark.parametrize(
    "name",
    [
        'Ann "A", <boss@evil.example.com>',
        "Ann\r\nBcc: x@evil.example.com",
        "Ann\x1b\u2028B",
        "Zo\u00eb",
    ],
)
def test_any_name_stays_one_sender_with_the_servers_address(w, smtp, name):
    w.ann.__class__.objects.filter(pk=w.ann.pk).update(first_name=name)
    tell(w)
    (mail,) = send(smtp)
    (sender,) = mail["From"].addresses
    assert sender.addr_spec == "shiso@example.com" and mail["Bcc"] is None
    assert sender.display_name.endswith(" (SHISO)") and sender.display_name.isprintable()
    assert smtp.messages[0]["to"] == ["amy@example.com"]


def test_the_system_is_the_sender_shiso(w, smtp):
    follow(w.amy, w.a.env)
    message = Message.objects.create(
        model="tenancy.environment", record_id=str(w.a.env.pk), kind="tracking",
        author=system_actor(), body="x",
    )  # fmt: skip
    routing.notify(message, [w.amy.pk])
    (mail,) = send(smtp)
    assert parseaddr(str(mail["From"])) == ("SHISO", "shiso@example.com")
    assert "System changed" in plain(mail)


def test_every_email_says_how_to_answer_and_how_to_stop_it(w, smtp):
    tell(w)
    (mail,) = send(smtp)
    assert mail["Reply-To"] is None and smtp.messages[0]["from"] == "shiso@example.com"
    for said in (plain(mail), html(mail)):
        assert NO_REPLY in said and "Open in SHISO" in said
        assert "You chose to be told by email." in said
        assert "https://shiso.example.com/preferences" in said


def test_the_emails_colours_are_the_apps(w):
    root = Path(__file__).parents[2]
    tokens = (root / "web/src/tokens/tokens.css").read_text(encoding="utf-8")
    page = (root / "platform/mail/templates/mail/notification.html").read_text(encoding="utf-8")
    used = set(re.findall(r"#[0-9a-f]{6}\b", page))
    assert used and used <= set(re.findall(r"#[0-9a-f]{6}\b", tokens))


# ---- what cannot go by email comes to the bell --------------------------------------------------


def row_of(person: Any) -> Any:
    return Notification.objects.get(person=person)


def test_without_an_active_mail_server_the_bell_is_told(w):
    mail_server(2525, active=False)
    tell(w)
    row = row_of(w.amy)
    assert (row.channel, row.read_at) == (Channel.BELL, None) and mails().count() == 0


def test_an_email_the_queue_gives_up_comes_back_to_the_bell_once(w):
    set_setting("base.mail_max_attempts", "1")
    forget()
    mail_server(closed_port())
    tell(w)
    assert row_of(w.amy).channel == Channel.EMAIL
    queue().send_due()
    row = row_of(w.amy)
    assert mails().get().state == "gave_up"
    assert (row.channel, row.read_at) == (Channel.BELL, None)
    assert mails().count() == 1 and queue().send_due() == 0


@pytest.mark.parametrize("address", ["", "not an address"])
def test_an_address_lost_while_the_email_waits_brings_it_to_the_bell(w, smtp, address):
    tell(w)
    w.amy.__class__.objects.filter(pk=w.amy.pk).update(email=address)
    assert send(smtp) == []
    row = row_of(w.amy)
    assert (row.channel, row.read_at) == (Channel.BELL, None)


def test_the_email_and_its_link_are_written_together(w, monkeypatch):
    """Outside a transaction a worker must not find the queued row without its notification."""
    mail_server(2525)
    follow(w.amy, w.a.env)
    message = Message.objects.create(
        model="tenancy.environment", record_id=str(w.a.env.pk), kind="message", body="x"
    )
    depth, add = [], queue().add

    def spy(*args: Any, **kwargs: Any) -> Any:
        depth.append(len(connection.savepoint_ids))
        return add(*args, **kwargs)

    monkeypatch.setattr(queue(), "add", spy)
    outside = len(connection.savepoint_ids)
    routing.notify(message, [w.amy.pk])
    assert depth and depth[0] > outside


def test_a_record_name_with_a_line_break_adds_no_header(w, smtp):
    w.a.env.__class__.objects.filter(pk=w.a.env.pk).update(name="Env\r\nBcc: x@example.com <b>")
    tell(w)
    (mail,) = send(smtp)
    assert mail["Bcc"] is None and smtp.messages[0]["to"] == ["amy@example.com"]
    assert "<b>" not in html(mail)


# ---- 19, 30: asked again, and removed ------------------------------------------------------------


@pytest.mark.parametrize("lost", ["grant", "switched off", "no address", "record gone"])
def test_whoever_lost_the_right_before_the_next_attempt_gets_nothing(w, smtp, lost):
    tell(w)
    if lost == "grant":
        Grant.objects.filter(user=w.amy).delete()
    elif lost == "switched off":
        w.amy.__class__.objects.filter(pk=w.amy.pk).update(is_active=False)
    elif lost == "no address":
        w.amy.__class__.objects.filter(pk=w.amy.pk).update(email="")
    else:
        Message.objects.update(record_id="999999")
    assert send(smtp) == []
    row = mails().get()
    assert row.state == "skipped" and row.last_error
    if lost != "no address":
        assert Notification.objects.get(person=w.amy).channel == Channel.EMAIL


def test_the_address_of_now_is_used(w, smtp):
    tell(w)
    w.amy.__class__.objects.filter(pk=w.amy.pk).update(email="new@example.com")
    (mail,) = send(smtp)
    assert mail["To"] == "new@example.com"


def test_an_edited_message_sends_the_new_text(w, smtp):
    message = tell(w, "old words")
    assert api_as(w.ann).patch(
        f"/api/v1/mail/messages/{message}/", {"body": "new words"}, format="json"
    ).status_code == 200  # fmt: skip
    (mail,) = send(smtp)
    assert "new words" in plain(mail) and "old words" not in plain(mail)


@pytest.mark.parametrize("how", ["message", "clear history", "record"])
def test_what_is_deleted_takes_its_unsent_emails_along(w, smtp, how):
    message = tell(w)
    say(w.ann, w.a.env, "sent already")
    mails().exclude(pk=Notification.objects.get(message=message, person=w.amy).mail_id).update(
        state="sent", next_attempt_at=None
    )
    if how == "message":
        assert api_as(w.ann).delete(f"/api/v1/mail/messages/{message}/").status_code == 204
    elif how == "clear history":
        with transaction.atomic():
            clear_history.delete_messages(list(Message.objects.values_list("pk", flat=True)))
    else:
        w.a.env.delete()
    assert not mails().filter(state__in=("queued", "failed")).exists()
    assert mails().filter(state="sent").count() == 1  # what went stays in the queue's record


# ---- 29: files ----------------------------------------------------------------------------------


def upload(name: str, size: int) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, b"x" * size)


def test_files_are_attached_while_the_email_stays_under_the_limit(w, smtp):
    tell(w, files=[upload("a.txt", 1000), upload("mail.eml", 10)])
    (mail,) = send(smtp)
    assert files(mail) == {"a.txt": b"x" * 1000, "mail.eml": b"x" * 10}
    assert "/attachments/" not in plain(mail)


def test_above_the_limit_all_files_become_links(w, smtp):
    set_setting("mail.email_max_mb", "1")
    forget()
    # 800 KB of files are more than 1 MB once encoded
    tell(w, files=[upload("big.bin", 800_000), upload("small.txt", 10)])
    (mail,) = send(smtp)
    assert files(mail) == {}
    links = re.findall(r"https://shiso\.example\.com/api/v1/mail/attachments/\d+/download",
                       plain(mail))  # fmt: skip
    assert len(links) == 2 and "big.bin" in plain(mail) and "small.txt" in html(mail)
    for said in (plain(mail), html(mail)):
        assert "too large to attach, sign in to SHISO to download" in said
        assert re.search(r"big\.bin.{0,20}\(781\.2\s+KB\)", said, re.S)


def test_files_this_process_cannot_read_become_links(w, smtp, settings, tmp_path):
    tell(w, files=[upload("a.txt", 10)])
    settings.MEDIA_ROOT = str(tmp_path / "elsewhere")  # a worker without the volume
    (mail,) = send(smtp)
    assert files(mail) == {} and "/download" in plain(mail)
    assert "not attached" in plain(mail) and "too large" not in plain(mail)


def test_a_link_to_a_file_asks_for_sign_in_and_checks_access(w):
    message = tell(w, files=[upload("a.txt", 10)])
    pk = Message.objects.get(pk=message).attachments.get().pk
    path = f"/api/v1/mail/attachments/{pk}/download"
    answer = Browser().get(path, HTTP_ACCEPT="text/html,*/*")
    assert answer.status_code == 302
    assert answer["Location"] == f"/accounts/login/?next={path}"
    assert Browser().get(path).status_code in (401, 403)  # not a browser: no redirect
    assert api_as(w.bob).get(path, HTTP_ACCEPT="text/html,*/*").status_code == 404


def test_after_sign_in_the_link_of_an_email_opens_the_file(w):
    message = tell(w, files=[upload("a.txt", 10)])
    pk = Message.objects.get(pk=message).attachments.get().pk
    browser = Browser()
    asked = browser.get(f"/api/v1/mail/attachments/{pk}/download", HTTP_ACCEPT="text/html,*/*")
    w.ann.set_password("a-long-enough-password-7")
    w.ann.save()
    secret = add_totp(w.ann)
    with clock():
        code_page = browser.post(
            asked["Location"], {"login": "ann", "password": "a-long-enough-password-7"}
        )
        code_taken = browser.post(code_page["Location"], {"code": code_at(secret)})
    signed_in = browser.get(code_taken["Location"])  # the step "Trust this browser", not ticked
    assert signed_in.status_code == 302, signed_in.content[:2000]
    assert signed_in["Location"] == f"/api/v1/mail/attachments/{pk}/download"


def test_a_failed_test_email_is_recorded_as_failed(w):
    server = mail_server(closed_port())
    response = api_as(w.admin).post(
        f"/api/v1/models/mail_server.mailserver/{server.pk}/actions/send_test", {}, format="json"
    )
    assert response.status_code == 200 and response.data["ok"] is False, response.content
    event = AuditEvent.objects.get(action="mailserver.test_email_sent")
    assert event.outcome == "failed"
