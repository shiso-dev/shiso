"""SEC-21: a weak secret key is refused on a real install even when SHISO_BASE_URL is left out."""

import pytest

LOAD = "from django.conf import settings; print(settings.SECRET_KEY)"
WEAK = "change-me-django-secret-key"


def load_without_base_url(run_python, hosts: str, **env: str):
    return run_python(
        LOAD,
        drop=("SHISO_BASE_URL", "SHISO_ALLOWED_HOSTS"),
        SHISO_DEBUG="false",
        SHISO_SECRET_KEY=WEAK,
        SHISO_ALLOWED_HOSTS=hosts,
        **env,
    )


@pytest.mark.parametrize(
    "hosts",
    ["shiso.example.com", "localhost,shiso.example.com", "127.0.0.1,[::1],shiso.example.com"],
)
def test_weak_key_refused_without_base_url_when_a_host_is_not_local(run_python, hosts):
    proc = load_without_base_url(run_python, hosts)
    assert proc.returncode != 0
    assert "ImproperlyConfigured" in proc.stderr
    assert "SHISO_SECRET_KEY" in proc.stderr


@pytest.mark.parametrize(
    "hosts", ["", "localhost", "localhost,127.0.0.1,[::1]", "localhost,127.0.0.1,::1"]
)
def test_weak_key_allowed_without_base_url_when_every_host_is_local(run_python, hosts):
    proc = load_without_base_url(run_python, hosts)
    assert proc.returncode == 0, proc.stderr


def test_weak_key_refused_with_https_base_url(run_python):
    proc = load_without_base_url(
        run_python, "localhost", SHISO_BASE_URL="https://shiso.example.com"
    )
    assert proc.returncode != 0
    assert "SHISO_SECRET_KEY" in proc.stderr
