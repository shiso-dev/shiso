"""An address changed while a message is on its way: nothing goes to the old one with what is
stored for the new one; the next try uses both of the new ones."""

from datetime import timedelta

import pytest
from django.utils import timezone

from base.mail_server import queue, services
from base.mail_server.models import MailServer
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring import delivery, dispatch
from monitoring.channels import webhook
from monitoring.channels.contract import SendResult
from monitoring.channels.target_check import Target
from monitoring.models import AlertRecipient, Channel, Delivery
from monitoring.tests.channel_helpers import (
    SPEC_SECRET,
    fake_smtp,
    make_channel,
    make_incident,
    make_world,
)

pytestmark = pytest.mark.django_db
OLD, NEW = "https://old.example.com/hook", "https://new.example.com/hook"


@pytest.fixture
def sent(monkeypatch) -> list[tuple[str, str]]:
    """What would leave: the host and the extra header's value."""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        webhook,
        "check_target",
        lambda url, **_: Target(url.split("/")[2], 443, "/hook", ("192.0.2.1",)),
    )

    def connect(target, headers, body, timeout, spent=0):
        calls.append((target.host, headers["x-team"]))
        return SendResult(ok=True)

    monkeypatch.setattr(webhook, "_connect_and_post", connect)
    return calls


@pytest.mark.parametrize("change", [{"url": NEW}, {"allow_private": True}])
def test_a_webhook_moved_after_the_lookup_is_not_posted(monkeypatch, sent, change):
    channel = make_channel(
        "webhook",
        url=OLD,
        secrets={"signing_secret": SPEC_SECRET, "header_value_x-team": "old-value"},
    )
    read = Channel.extra_headers

    def change_first(self):
        monkeypatch.setattr(Channel, "extra_headers", read)
        Channel.objects.filter(pk=self.pk).update(**change)
        self.set_secret("header_value_x-team", "new-value")
        return read(self)

    monkeypatch.setattr(Channel, "extra_headers", change_first)
    result = webhook.post(channel, {})
    assert (result.ok, result.skipped, sent) == (False, False, [])
    assert result.error == services.ADDRESS_CHANGED
    again = Channel.objects.get(pk=channel.pk)
    assert webhook.post(again, {}).ok
    assert sent == [(again.url.split("/")[2], "new-value")]


@pytest.mark.parametrize("change", ["host", "port", "security", "user"])
def test_a_mail_server_changed_after_it_was_read_gets_nothing(monkeypatch, change):
    with fake_smtp() as smtp:
        server = MailServer.objects.create(
            name="Main",
            host="127.0.0.1",
            port=smtp.port,
            security="none",
            user="mailer",
            from_address="shiso@example.com",
        )
        server.set_password("old-password")
        new = {"host": "smtp.example.com", "port": 2525, "security": "ssl", "user": "other"}
        read = MailServer.read_password

        def change_first(self):
            MailServer.objects.filter(pk=self.pk).update(**{change: new[change]})
            return read(self)

        monkeypatch.setattr(MailServer, "read_password", change_first)
        result = services.deliver(server, "a@example.com", "Subject", "Text")
    assert (result.ok, result.error) == (False, services.ADDRESS_CHANGED)
    assert (smtp.messages, smtp.logins) == ([], [])


def later() -> None:
    """A run when every retry is due."""
    past = timezone.now() + timedelta(days=1)
    delivery.send_due(now=past)
    queue.send_due(now=past)


def test_a_delivery_given_up_for_the_address_is_tried_again(monkeypatch, sent):
    ensure_roles()
    make_admin("moved-admin")
    _, _, env = make_world()
    channel = make_channel(
        "webhook",
        url=OLD,
        secrets={"signing_secret": SPEC_SECRET, "header_value_x-team": "old-value"},
    )
    AlertRecipient.objects.create(channel=channel)
    dispatch.dispatch(make_incident(env), "opened")
    read = Channel.extra_headers

    def change_first(self):
        monkeypatch.setattr(Channel, "extra_headers", read)
        Channel.objects.filter(pk=self.pk).update(url=NEW)
        self.set_secret("header_value_x-team", "new-value")
        return read(self)

    monkeypatch.setattr(Channel, "extra_headers", change_first)
    delivery.send_due()
    row = Delivery.objects.get(channel=channel)
    assert (row.state, row.last_error, sent) == ("failed", services.ADDRESS_CHANGED, [])
    assert row.next_attempt_at
    later()
    assert sent == [("new.example.com", "new-value")]


def test_an_email_given_up_for_the_server_is_tried_again(monkeypatch):
    queue.register("test.moved", lambda row: queue.Content("Subject", "Text"), lambda row: None)
    try:
        with fake_smtp() as old, fake_smtp() as new:
            server = MailServer.objects.create(
                name="Main",
                host="127.0.0.1",
                port=old.port,
                security="none",
                user="mailer",
                from_address="shiso@example.com",
            )
            server.set_password("old-password")
            read = MailServer.read_password

            def change_first(self):
                monkeypatch.setattr(MailServer, "read_password", read)
                MailServer.objects.filter(pk=self.pk).update(port=new.port)
                self.set_password("new-password")
                return read(self)

            monkeypatch.setattr(MailServer, "read_password", change_first)
            row = queue.add("a@example.com", source="test.moved")
            queue.send_due()
            row.refresh_from_db()
            assert (row.state, row.last_error) == ("failed", services.ADDRESS_CHANGED)
            assert row.next_attempt_at and not old.logins and not new.logins
            later()
        assert (old.logins, new.logins) == ([], [("mailer", "new-password")])
    finally:
        queue.unregister("test.moved")
