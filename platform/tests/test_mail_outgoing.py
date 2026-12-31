"""Emails from the chatter: who gets one, what it holds, the signed addresses, the files, and what
removes an unsent one. Sent for real to a local test server."""

import email
import re
from collections.abc import Iterator
from email.message import EmailMessage
from email.policy import default as email_policy
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest
from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import Client as Browser

from base.accounts.models import Grant
from base.audit.models import AuditEvent
from base.configuration.values import forget
from base.tests.invitations_grants_helpers import api_as
from base.tests.m02_world import ensure_roles
from mail import clear_history, followers, routing
from mail.models import Channel, Message, Notification, PersonSettings
from monitoring.tests.channel_helpers import closed_port, fake_smtp, set_setting
from tests import chatter_world as world
from tests.test_mail_queue import mail_server

DOMAIN = "mail.example.com"
SECRET_NAME = "Project a"  # a linked record of the environment
pytestmark = pytest.mark.django_db


def queue() -> Any:
    return import_module("base.mail_server.queue")


def addresses() -> Any:
    return import_module("mail.outgoing.addresses")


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


@pytest.fixture
def domain(w: Any) -> None:
    set_setting("mail.catchall_domain", DOMAIN)
    forget()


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
    return [email.message_from_string(m["data"], policy=email_policy) for m in smtp.messages]


def part(mail: EmailMessage, kind: str) -> str:
    found: Any = mail.get_body((kind,))
    return str(found.get_content())


def plain(mail: EmailMessage) -> str:
    return part(mail, "plain")


def html(mail: EmailMessage) -> str:
    return part(mail, "html")


def files(mail: EmailMessage) -> dict[str, Any]:
    return {str(p.get_filename()): p.get_payload(decode=True) for p in mail.iter_attachments()}


# ---- 18: signed addresses -----------------------------------------------------------------------


def test_a_reply_and_a_bounce_address_verify_and_nothing_else_does(w, settings):
    made = addresses().reply_address("note", w.a.env, w.amy.pk, DOMAIN)
    local, _, domain = made.partition("@")
    assert domain == DOMAIN and local.startswith("reply+") and len(local) <= 64
    found = addresses().read_reply(made)
    assert found == ("note", "tenancy.environment", str(w.a.env.pk), w.amy.pk)
    assert addresses().read_reply(made.upper()) == found  # a mail server changed the case
    for i, char in enumerate(local):
        changed = local[:i] + ("2" if char != "2" else "3") + local[i + 1 :]
        assert addresses().read_reply(f"{changed}@{DOMAIN}") is None, changed
    bounce = addresses().bounce_address(1234567, DOMAIN)
    assert addresses().read_bounce(bounce) == 1234567
    assert addresses().read_reply(bounce) is None and addresses().read_bounce(made) is None
    swapped = "bounce+" + local.removeprefix("reply+")
    assert addresses().read_bounce(f"{swapped}@{DOMAIN}") is None
    for junk in ("", "reply+", "reply+\u212a.1.1.x@example.com", "reply+_1.+1. 1.x", "a@example.com"):
        assert addresses().read_reply(junk) is None and addresses().read_bounce(junk) is None

    old = settings.SECRET_KEY
    settings.SECRET_KEY, settings.SECRET_KEY_FALLBACKS = "a-new-key" * 8, [old]
    assert addresses().read_reply(made) == found
    settings.SECRET_KEY_FALLBACKS = []
    assert addresses().read_reply(made) is None


def test_the_longest_reply_address_fits_and_verifies(w, monkeypatch):
    """A UUID record, a person and a content type far above any real number."""
    from django.contrib.contenttypes.models import ContentType
    from django.utils.module_loading import import_string

    operation = import_string("fleet.operations.models.Operation")(
        pk="ffffffff-ffff-ffff-ffff-ffffffffffff"
    )
    meta = operation._meta
    found = SimpleNamespace(pk=46655, app_label=meta.app_label, model=meta.model_name)
    monkeypatch.setattr(ContentType.objects, "get_for_model", lambda *a, **k: found)
    monkeypatch.setattr(ContentType.objects, "get_for_id", lambda pk: found)
    local = addresses().reply_address("message", operation, 2**31 - 1, DOMAIN).partition("@")[0]
    assert len(local) <= 64, len(local)
    assert addresses().read_reply(local)[2] == str(operation.pk)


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
    follow(w.amy, w.a.env)
    with pytest.raises(RuntimeError), transaction.atomic():
        say(w.ann, w.a.env)
        assert mails().count() == 1
        raise RuntimeError
    assert mails().count() == 0 and Message.objects.filter(kind="message").count() == 0


def test_the_email_counts_as_read_when_it_is_queued(w):
    tell(w)
    row = Notification.objects.get(person=w.amy)
    assert row.read_at is not None and row.mail == mails().get()


def test_text_and_html_with_author_record_text_and_link(w, smtp):
    tell(w, "Disk is <full> & slow\nsecond line")
    (mail,) = send(smtp)
    link = f"https://shiso.example.com/environments/{w.a.env.pk}"
    for part in (plain(mail), html(mail)):
        assert "ann" in part and "Env a" in part and link in part
        assert SECRET_NAME not in part
    assert "Disk is <full> & slow" in plain(mail)
    assert "Disk is &lt;full&gt; &amp; slow" in html(mail) and "<full>" not in html(mail)
    assert "Env a" in mail["Subject"] and SECRET_NAME not in mail["Subject"]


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
    assert first["From"] == "shiso@example.com"


def test_a_record_name_with_a_line_break_adds_no_header(w, smtp, domain):
    w.a.env.__class__.objects.filter(pk=w.a.env.pk).update(name="Env\r\nBcc: x@example.com <b>")
    tell(w)
    (mail,) = send(smtp)
    assert mail["Bcc"] is None and smtp.messages[0]["to"] == ["amy@example.com"]
    assert "<b>" not in html(mail)


# ---- 27, 28: reply and bounce addresses ---------------------------------------------------------


def test_without_a_domain_there_is_no_reply_address_and_the_email_says_so(w, smtp):
    tell(w)
    (mail,) = send(smtp)
    assert mail["Reply-To"] is None and smtp.messages[0]["from"] == "shiso@example.com"
    assert "Replies to this email are not read." in plain(mail)


def test_with_a_domain_replies_and_bounces_are_signed(w, smtp, domain):
    tell(w)
    (mail,) = send(smtp)
    found = addresses().read_reply(str(mail["Reply-To"]))
    assert found == ("message", "tenancy.environment", str(w.a.env.pk), w.amy.pk)
    assert addresses().read_bounce(smtp.messages[0]["from"]) == mails().get().pk
    assert mail["From"] == "shiso@example.com" and "not read" not in plain(mail)


def test_a_mentioned_person_who_does_not_follow_gets_a_reply_address(w, smtp, domain):
    say(w.ann, w.a.env, "look @amy", kind="note", mentions=[w.amy.pk])
    (mail,) = send(smtp)
    found = addresses().read_reply(str(mail["Reply-To"]))
    assert found == ("note", "tenancy.environment", str(w.a.env.pk), w.amy.pk)


def test_the_domain_setting_takes_a_plain_domain_only(w):
    check = import_module("mail.outgoing.addresses").check_domain
    for good in ("", "mail.example.com", "xn--bcher-kva.example"):
        check(good)
    for bad in ("a@b.example", "https://b.example", "b.example/x", "b.example:25", "localhost",
                "b .example", "b.example\r\n", "-b.example", "b..example"):  # fmt: skip
        with pytest.raises((ValueError, ValidationError)):
            check(bad)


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


def test_files_this_process_cannot_read_become_links(w, smtp, settings, tmp_path):
    tell(w, files=[upload("a.txt", 10)])
    settings.MEDIA_ROOT = str(tmp_path / "elsewhere")  # a worker without the volume
    (mail,) = send(smtp)
    assert files(mail) == {} and "/download" in plain(mail)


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
    signed_in = browser.post(
        asked["Location"], {"login": "ann", "password": "a-long-enough-password-7"}
    )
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
