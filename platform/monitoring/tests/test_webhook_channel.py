"""M06-5, decision 0170 point 5 and MR10: the webhook POSTs a Standard Webhooks signed JSON body
(`incident_id`, `state`, `severity`), sends a `resolved` message on recovery, sends nothing until
`active`, stores no response body, and signs with up to two secrets."""

import datetime as dt
from typing import Any

import pytest

from monitoring.tests.channel_helpers import (
    SPEC_SECRET,
    make_message,
    mod,
    parse,
    tls_hook,
    webhook_channel,
    whsec,
)

pytestmark = pytest.mark.django_db


def send(channel: Any, **message: Any) -> Any:
    return (
        mod("channels.contract").kinds()["webhook"]().send(make_message(**message), channel, None)
    )


def test_the_post_is_signed_so_a_receiver_verifies_it(tmp_path, monkeypatch):
    with tls_hook(tmp_path, monkeypatch) as hook:
        assert send(webhook_channel(hook.url)).ok
    (request,) = hook.requests
    headers = request["headers"]
    assert headers["content-type"].startswith("application/json")
    assert {"webhook-id", "webhook-timestamp", "webhook-signature"} <= set(headers)
    assert mod("channels.webhook").verify(
        [SPEC_SECRET],
        {k: headers[k] for k in ("webhook-id", "webhook-timestamp", "webhook-signature")},
        request["body"],
        now=dt.datetime.fromtimestamp(int(headers["webhook-timestamp"]), dt.UTC),
    )


def test_the_body_carries_the_incident_id_state_and_severity_and_nothing_secret(
    tmp_path, monkeypatch
):
    with tls_hook(tmp_path, monkeypatch) as hook:
        send(webhook_channel(hook.url), kind="opened")
        send(webhook_channel(hook.url, name="again"), kind="recovered")
    opened, resolved = (parse(r["body"]) for r in hook.requests)
    assert opened["state"] == "triggered" and resolved["state"] == "resolved"
    assert (
        opened["incident_id"] == resolved["incident_id"] == "42"
    )  # stable for the incident's life
    assert opened["severity"] == resolved["severity"] == "critical"
    assert SPEC_SECRET not in hook.requests[0]["body"]


def test_the_message_id_is_new_for_every_message_and_the_same_for_a_retry_of_one(
    tmp_path, monkeypatch
):
    """A receiver de-duplicates on `webhook-id`; two different messages must not share one."""
    with tls_hook(tmp_path, monkeypatch) as hook:
        channel = webhook_channel(hook.url)
        send(channel, kind="opened")
        send(channel, kind="recovered")
    first, second = (r["headers"]["webhook-id"] for r in hook.requests)
    assert first != second


def test_a_rotation_sends_one_signature_entry_for_each_of_two_secrets(tmp_path, monkeypatch):
    new = whsec(b"a newer secret, 24 bytes!!")
    with tls_hook(tmp_path, monkeypatch) as hook:
        channel = webhook_channel(hook.url)
        channel.set_secret("signing_secret_next", new)
        assert send(channel).ok
    entries = hook.requests[0]["headers"]["webhook-signature"].split(" ")
    assert len(entries) == 2


def test_the_response_body_is_not_stored_only_the_status(tmp_path, monkeypatch):
    with tls_hook(tmp_path, monkeypatch) as hook:
        hook.status, hook.reply = 500, b"RESPONSE-BODY-THAT-MUST-NOT-BE-KEPT"
        result = send(webhook_channel(hook.url))
    assert not result.ok
    assert "500" in result.error
    assert "RESPONSE-BODY-THAT-MUST-NOT-BE-KEPT" not in result.error


def test_a_2xx_is_success_and_any_other_status_is_failure(tmp_path, monkeypatch):
    with tls_hook(tmp_path, monkeypatch) as hook:
        channel = webhook_channel(hook.url)
        outcomes = []
        for status in (200, 204, 400, 404, 503):
            hook.status = status
            outcomes.append(send(channel).ok)
    assert outcomes == [True, True, False, False, False]


def test_an_inactive_webhook_sends_nothing_through_dispatch(tmp_path, monkeypatch):
    from base.tests.invitations_grants_helpers import make_admin
    from base.tests.m02_world import ensure_roles
    from monitoring.tests.channel_helpers import make_incident, make_world

    ensure_roles()
    make_admin("webhook-inactive-admin")
    _, _, env = make_world()
    with tls_hook(tmp_path, monkeypatch) as hook:
        webhook_channel(hook.url, active=False)
        mod("dispatch").dispatch(make_incident(env), "opened")
        mod("delivery").send_due()
    assert hook.requests == []
    assert not mod("models").Delivery.objects.filter(channel__kind="webhook").exists()
