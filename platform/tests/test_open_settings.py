"""SHISO does not start with open settings; a proxy count that is too high answers 400 (inet2)."""

import logging
from typing import Any

import pytest

from base.audit.models import ServerError
from base.tests.invitations_grants_helpers import make_admin

LOAD = "from django.conf import settings; print(settings.SECRET_KEY)"
REAL_KEY = "MTExMTExMTExMTExMTExMTExMTExMTExMTExMTExMTE="
PUBLIC = {
    "SHISO_BASE_URL": "https://shiso.example.com",
    "SHISO_ALLOWED_HOSTS": "shiso.example.com",
    "SHISO_TRUSTED_PROXY_COUNT": "1",
}
SHORT = "short-secret-value"


def refused(run_python: Any, *names: str, **env: str) -> str:
    proc = run_python(LOAD, **env)
    assert proc.returncode != 0, "started"
    message = str(proc.stderr).split("ImproperlyConfigured: ", 1)[-1]
    for name in names:
        assert name in message, proc.stderr
    for value in env.values():
        if len(value) > 12:
            assert value not in message, message
    return message


def test_the_public_settings_start(run_python):
    proc = run_python(LOAD, **PUBLIC)
    assert proc.returncode == 0, proc.stderr


# rule 4
def test_https_without_a_proxy_is_refused(run_python):
    message = refused(
        run_python, "SHISO_TRUSTED_PROXY_COUNT", **PUBLIC | {"SHISO_TRUSTED_PROXY_COUNT": "0"}
    )
    assert "1 for one" in message and "2 for" in message


# rule 6: what counts as public, shown by debug being refused
@pytest.mark.parametrize(
    "host",
    ["shiso.example.com", ".example.com", "203.0.113.5", "8.8.8.8", "[2606:4700::1111]"],
)
def test_a_public_host_is_a_real_installation_even_with_debug(run_python, host):
    public_ip = host.startswith("203.")  # documentation range: Python calls it private
    proc = run_python(
        LOAD, SHISO_DEBUG="true", SHISO_ALLOWED_HOSTS=host, SHISO_BASE_URL="http://localhost"
    )
    assert (proc.returncode == 0) is public_ip, proc.stderr
    if not public_ip:
        assert "SHISO_DEBUG" in proc.stderr


@pytest.mark.parametrize(
    "host",
    ["dev", "a.localhost", "a.test", "host.docker.internal", "a.local", "shiso.lan",
     "pi.home.arpa", "192.168.1.20", "10.0.0.5", "169.254.1.1", "[fd00::1]", "[fe80::1]"],
)  # fmt: skip
def test_a_name_of_the_own_network_starts_over_http_with_debug(run_python, host):
    proc = run_python(
        LOAD, SHISO_DEBUG="true", SHISO_ALLOWED_HOSTS=host, SHISO_BASE_URL=f"http://{host}:8000"
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("host", ["shiso.lan", "192.168.1.20", "dev", "host.docker.internal"])
def test_the_own_network_over_http_starts_without_debug(run_python, host):
    proc = run_python(LOAD, SHISO_ALLOWED_HOSTS=host, SHISO_BASE_URL=f"http://{host}:8000")
    assert proc.returncode == 0, proc.stderr


def test_any_host_with_debug_on_localhost_starts(run_python):
    proc = run_python(
        LOAD, SHISO_DEBUG="true", SHISO_ALLOWED_HOSTS="*", SHISO_BASE_URL="http://localhost:8000"
    )
    assert proc.returncode == 0, proc.stderr


# rule 7
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SHISO_DEBUG", "true"),
        ("SHISO_ALLOWED_HOSTS", "shiso.example.com,*"),
        ("SHISO_SECRET_KEY", SHORT),
        ("SHISO_SECRET_KEY", "ab" * 40),
        ("SHISO_SECRET_KEY", "django-insecure-" + "abcdefghij" * 5),
    ],
)
def test_a_real_installation_refuses(run_python, name, value):
    refused(run_python, name, **PUBLIC | {name: value})


def test_old_secret_keys_are_not_measured(run_python):
    proc = run_python(LOAD, SHISO_SECRET_KEY_FALLBACKS=SHORT, **PUBLIC)
    assert proc.returncode == 0, proc.stderr


# rule 8
@pytest.mark.parametrize("debug", ["true", "false"])
def test_a_public_address_over_http_is_refused(run_python, debug):
    refused(
        run_python,
        "SHISO_BASE_URL",
        SHISO_BASE_URL="http://shiso.example.com",
        SHISO_DEBUG=debug,
    )


@pytest.mark.parametrize("base_url", [None, "http://localhost:8000"])
def test_a_public_name_among_the_hosts_needs_an_https_base_url(run_python, base_url):
    env = {"SHISO_ALLOWED_HOSTS": "localhost,shiso.example.com"}
    if base_url:
        env["SHISO_BASE_URL"] = base_url
    proc = run_python(LOAD, drop=() if base_url else ("SHISO_BASE_URL",), **env)
    assert proc.returncode != 0
    assert "SHISO_BASE_URL" in proc.stderr


@pytest.mark.parametrize(
    "base_url", ["shiso.lan", "http:shiso.lan", "https:/shiso.lan", "HTTPS://shiso.lan", "http://"]
)
def test_a_base_url_without_a_scheme_or_a_host_is_refused(run_python, base_url):
    refused(run_python, "SHISO_BASE_URL", SHISO_BASE_URL=base_url)


@pytest.mark.parametrize("scheme", ["HTTP", "HTTPS", "ftp"])
def test_only_a_base_url_written_https_passes_on_a_public_name(run_python, scheme):
    env = PUBLIC | {"SHISO_BASE_URL": f"{scheme}://shiso.example.com"}
    refused(run_python, "SHISO_BASE_URL", **env)


# rule 9
def test_every_wrong_setting_is_named_in_one_start(run_python):
    refused(
        run_python,
        "SHISO_DEBUG",
        "SHISO_ALLOWED_HOSTS",
        "SHISO_SECRET_KEY",
        "SHISO_BASE_URL",
        SHISO_DEBUG="true",
        SHISO_ALLOWED_HOSTS="*",
        SHISO_SECRET_KEY=SHORT,
        SHISO_BASE_URL="http://shiso.example.com",
    )
    refused(
        run_python,
        "SHISO_TRUSTED_PROXY_COUNT",
        "SHISO_SECRET_KEY",
        SHISO_SECRET_KEY=SHORT,
        SHISO_BASE_URL="https://shiso.example.com",
    )


# rule 5
def sign_in(client: Any, forwarded: str) -> Any:
    return client.post(
        "/accounts/login/",
        {"login": "nobody", "password": "wrong-password"},
        HTTP_X_FORWARDED_FOR=forwarded,
    )


@pytest.mark.django_db
def test_a_proxy_count_that_is_too_high_answers_400(client, settings, caplog):
    settings.ALLAUTH_TRUSTED_PROXY_COUNT = 2
    client.raise_request_exception = False
    with caplog.at_level(logging.WARNING):
        answer = sign_in(client, "203.0.113.5")
    assert answer.status_code == 400
    assert answer["Content-Type"].startswith("text/plain") and answer.content
    named = [r for r in caplog.records if "SHISO_TRUSTED_PROXY_COUNT" in r.getMessage()]
    assert len(named) == 1 and not named[0].exc_info
    assert not ServerError.objects.exists()


@pytest.mark.django_db
def test_a_signed_in_person_is_not_stopped_by_a_count_that_is_too_high(client, settings, caplog):
    client.force_login(make_admin("proxy-boss"))
    settings.ALLAUTH_TRUSTED_PROXY_COUNT = 2
    client.raise_request_exception = False
    with caplog.at_level(logging.WARNING):
        answer = client.get("/accounts/2fa/", HTTP_X_FORWARDED_FOR="203.0.113.5")
    assert answer.status_code in (200, 302)
    assert "SHISO_TRUSTED_PROXY_COUNT" not in caplog.text
    assert not ServerError.objects.exists()
