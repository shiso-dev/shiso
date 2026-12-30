"""M06-5 security review round: recipient edits are audited, a header value cannot break or leak
through a send, the test email is scrubbed, a secret does not follow a changed destination, bounds
on timeout and retry steps, removable secrets, NAT64 targets refused, rows of an inactive channel
are skipped."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from base.audit.models import AuditEvent
from base.configuration import services as configuration
from base.configuration.models import Setting
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from monitoring.tests.channel_helpers import (
    SPEC_SECRET,
    make_channel,
    make_incident,
    make_world,
    mod,
    tls_hook,
    webhook_channel,
)

pytestmark = pytest.mark.django_db
CHANNELS = "/api/v1/models/monitoring.channel/"
RECIPIENTS = "/api/v1/models/monitoring.alertrecipient/"


@pytest.fixture
def api() -> APIClient:
    ensure_roles()
    client = APIClient()
    client.force_authenticate(make_admin("fixes-admin"))
    return client


def hook_body(**extra: Any) -> dict[str, Any]:
    return {
        "name": "Hook",
        "kind": "webhook",
        "url": "https://93.184.216.34/hook",
        "signing_secret": SPEC_SECRET,
        **extra,
    }


# 1. recipient edits ------------------------------------------------------------------------


def test_editing_a_recipient_is_audited_and_a_partial_patch_keeps_the_rest(api):
    _, _, env = make_world()
    row = mod("models").AlertRecipient.objects.create(address="a@partner.example.com")
    response = api.patch(f"{RECIPIENTS}{row.pk}", {"environment": env.pk}, format="json")
    assert response.status_code == 200, response.content
    row.refresh_from_db()
    assert (row.address, row.environment_id) == ("a@partner.example.com", env.pk)
    event = AuditEvent.objects.filter(action="monitoring.recipient_changed").latest("id")
    assert event.target_id == str(row.pk)


# 2. header values --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        [{"name": "X-A", "value": "a\r\nInjected: 1"}],
        [{"name": "X-A", "value": "caf\u00e9\u20ac"}],
        [{"name": "webhook-id", "value": "x"}],
        [{"name": "Host", "value": "x"}],
        [{"name": "Content-Type", "value": "x"}],
    ],
)
def test_a_bad_extra_header_is_refused_when_saved(api, headers):
    assert api.post(CHANNELS, hook_body(headers=headers), format="json").status_code == 400


def test_a_stored_bad_header_value_never_reaches_the_delivery_error(tmp_path, monkeypatch):
    marker = "header-marker-zz\r\nInjected: 1"
    channel = webhook_channel("https://127.0.0.1:9")  # replaced below by a live hook
    with tls_hook(tmp_path, monkeypatch) as hook:
        channel.url = hook.url + "/hook"
        channel.save()
        channel.set_secret("header_value_x-a", marker)
        result = mod("channels.webhook").post(channel, {"a": 1})
    assert not result.ok
    assert "header-marker-zz" not in result.error and "Injected" not in result.error


# 5. a secret does not follow a new destination ---------------------------------------------


def test_a_new_webhook_url_needs_the_secret_again(api):
    channel_id = api.post(CHANNELS, hook_body(), format="json").json()["id"]
    other = {"url": "https://93.184.216.35/hook"}
    assert api.patch(f"{CHANNELS}{channel_id}", other, format="json").status_code == 400
    ok = api.patch(
        f"{CHANNELS}{channel_id}", {**other, "signing_secret": SPEC_SECRET}, format="json"
    )
    assert ok.status_code == 200, ok.content


# 6. timeout --------------------------------------------------------------------------------


def test_the_timeout_has_an_upper_bound(api):
    assert api.post(CHANNELS, hook_body(timeout=31), format="json").status_code == 400
    assert api.post(CHANNELS, hook_body(timeout=30), format="json").status_code == 201


def test_a_webhook_attempt_stops_at_its_total_deadline(monkeypatch):
    spent: list[float] = []
    webhook = mod("channels.webhook")

    class Slow:
        def __init__(self, target: Any, address: str, timeout: float) -> None:
            spent.append(timeout)

        def connect(self) -> None:
            raise OSError("slow")

        def close(self) -> None:
            pass

    clock = iter([0.0, 16.0, 32.0, 48.0])
    monkeypatch.setattr(webhook, "PinnedConnection", Slow)
    monkeypatch.setattr(webhook, "monotonic", lambda: next(clock))
    target = webhook.Target("h", 443, "/", ("1.1.1.1", "1.1.1.2", "1.1.1.3"))
    result = webhook._connect_and_post(target, {}, "{}", 10)
    assert not result.ok
    assert len(spent) < 3  # the third address is not tried: three timeouts are spent


# 7. retry steps ----------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["", "0", "a,b", "-5", "1,,2", "1, 0", "1.5", "1530120", "5,10081"])
def test_bad_retry_steps_are_refused(bad):
    row = Setting.objects.get(key="base.mail_retry_minutes")
    with pytest.raises(ValueError):
        configuration.check(row, bad)


def test_good_retry_steps_pass():
    configuration.check(Setting.objects.get(key="base.mail_retry_minutes"), "1, 5,30,10080")


# 8. removing secrets -----------------------------------------------------------------------


def test_the_next_signing_secret_and_a_header_can_be_removed(api):
    body = hook_body(signing_secret_next=SPEC_SECRET, headers=[{"name": "X-Team", "value": "t"}])
    channel_id = api.post(CHANNELS, body, format="json").json()["id"]
    channel = mod("models").Channel.objects.get(pk=channel_id)
    assert channel.has_secret("signing_secret_next") and channel.extra_headers() == {"x-team": "t"}
    removed = api.post(f"{CHANNELS}{channel_id}/actions/remove_next_secret", {}, format="json")
    assert removed.status_code == 200, removed.content
    response = api.patch(f"{CHANNELS}{channel_id}", {"headers": []}, format="json")
    assert response.status_code == 200, response.content
    assert not channel.has_secret("signing_secret_next") and channel.extra_headers() == {}
    assert channel.has_secret("signing_secret")  # the main secret stays


# 9. NAT64 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["[64:ff9b::7f00:1]", "[64:ff9b::a00:1]", "[64:ff9b:1::1]"])
def test_nat64_addresses_are_refused(host):
    target_check = mod("channels.target_check")
    with pytest.raises(target_check.TargetRefused):
        target_check.check_target(f"https://{host}/x")


# 10. rows of an inactive channel -----------------------------------------------------------


def test_rows_of_an_inactive_channel_are_skipped_not_left_queued():
    _, _, env = make_world()
    channel = make_channel("sample_chat", "off", active=False)
    row = mod("models").Delivery.objects.create(
        channel=channel, incident=make_incident(env), message_kind="opened"
    )
    mod("delivery").send_due()
    row.refresh_from_db()
    assert row.state == "skipped" and row.attempts == 0
