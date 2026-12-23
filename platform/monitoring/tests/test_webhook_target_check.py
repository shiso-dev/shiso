"""M06-5 (e), security review: https only; private, loopback and link-local targets refused when
saved and again at connect time (a name that resolves to one later is refused); no redirect is
followed. An administrator may allow private targets per channel."""

import socket

import pytest
from django.core.exceptions import ValidationError

from monitoring.tests.channel_helpers import (
    make_channel,
    make_message,
    mod,
    tls_hook,
    webhook_channel,
)

pytestmark = pytest.mark.django_db

PUBLIC = "93.184.216.34"
REFUSED = [
    "http://hooks.example.com/x",  # not https
    "ftp://hooks.example.com/x",
    "https://127.0.0.1/x",
    "https://localhost/x",
    "https://[::1]/x",
    "https://10.0.0.5/x",
    "https://172.16.4.4/x",
    "https://192.168.1.1/x",
    "https://169.254.169.254/latest/meta-data/",  # cloud metadata, link-local
    "https://[fe80::1]/x",
    "https://[fd00::1]/x",  # unique local
    "https://0.0.0.0/x",
    "https://[::ffff:127.0.0.1]/x",  # IPv4-mapped loopback
    "https://2130706433/x",  # decimal loopback
    "https://user:pw@hooks.example.com/x",  # credentials in the URL
]


@pytest.fixture
def dns(monkeypatch):
    """Names resolve to what the test says; `answer[0]` can change between save and connect."""
    answer = [PUBLIC]

    def fake(host, port, *args, **kwargs):
        if host.replace(".", "").isdigit() or ":" in host or host in ("localhost",):
            return real(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (answer[0], port or 443))]

    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return answer


@pytest.mark.parametrize("url", REFUSED)
def test_an_unsafe_url_is_refused(url, dns):
    with pytest.raises(mod("channels.target_check").TargetRefused):
        mod("channels.target_check").check_target(url)


def test_a_public_https_url_passes(dns):
    mod("channels.target_check").check_target("https://hooks.example.com/alerts")


def test_a_name_that_resolves_to_a_private_address_is_refused(dns):
    dns[0] = "10.1.2.3"
    with pytest.raises(mod("channels.target_check").TargetRefused):
        mod("channels.target_check").check_target("https://hooks.example.com/alerts")


@pytest.mark.parametrize("url", [u for u in REFUSED if u.startswith("https://") and "@" not in u])
def test_the_channel_may_allow_a_private_target_but_never_plain_http(url, dns):
    mod("channels.target_check").check_target(url, allow_private=True)
    with pytest.raises(mod("channels.target_check").TargetRefused):
        mod("channels.target_check").check_target(
            url.replace("https://", "http://"), allow_private=True
        )


def test_saving_a_channel_with_an_unsafe_url_is_refused(dns):
    channel = make_channel("webhook", "Bad", url="https://10.0.0.5/x", allow_private=False)
    with pytest.raises(ValidationError):
        channel.full_clean()
    with pytest.raises(ValidationError):
        make_channel("webhook", "Plain", url="http://hooks.example.com/x").full_clean()


def test_a_name_that_turns_private_after_saving_is_refused_at_connect_time(
    dns, tmp_path, monkeypatch
):
    with tls_hook(tmp_path, monkeypatch) as hook:
        channel = make_channel(
            "webhook",
            "Rebinding",
            url=f"https://hooks.example.com:{hook.url.rsplit(':', 1)[1]}/hook",
            allow_private=False,
            secrets={"signing_secret": "whsec_" + "QUJD" * 8},
        )
        channel.full_clean()  # public when saved
        dns[0] = "127.0.0.1"  # then the name points at the server itself
        result = mod("channels.contract").kinds()["webhook"]().send(make_message(), channel, None)
        assert not result.ok
        assert hook.requests == []


def test_a_private_target_is_never_connected_to_unless_allowed(tmp_path, monkeypatch):
    with tls_hook(tmp_path, monkeypatch) as hook:
        channel = webhook_channel(hook.url, allow_private=False)
        result = mod("channels.contract").kinds()["webhook"]().send(make_message(), channel, None)
        assert not result.ok
        assert hook.requests == []


def test_a_redirect_is_not_followed(tmp_path, monkeypatch):
    with tls_hook(tmp_path, monkeypatch) as hook:
        hook.status, hook.location = 302, "/elsewhere"
        channel = webhook_channel(hook.url, allow_private=True)
        result = mod("channels.contract").kinds()["webhook"]().send(make_message(), channel, None)
        assert not result.ok
        assert [r["path"] for r in hook.requests] == ["/hook"]  # never /elsewhere
