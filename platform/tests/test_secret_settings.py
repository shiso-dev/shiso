"""Placeholder secrets (SEC-21, Q6 a) and NAME_FILE secrets (REL-16) in shiso/settings.py."""

from pathlib import Path

import pytest

from base.tests.environment import FAKE_ENV

LOAD = "from django.conf import settings; print(settings.SECRET_KEY)"
PLACEHOLDERS = {
    "SHISO_SECRET_KEY": "change-me-django-secret-key",
    "SHISO_DB_PASSWORD": "change-me-app",
    "SHISO_MFA_ENCRYPTION_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
}


@pytest.mark.parametrize("name", sorted(PLACEHOLDERS))
@pytest.mark.parametrize(
    "base_url", ["http://shiso.example.com", "http://10.0.0.5:8000", "https://shiso.example.com"]
)
def test_placeholder_refused_when_debug_off_and_host_not_localhost(run_python, name, base_url):
    proc = run_python(
        LOAD, SHISO_BASE_URL=base_url, SHISO_DEBUG="false", **{name: PLACEHOLDERS[name]}
    )
    assert proc.returncode != 0
    assert "ImproperlyConfigured" in proc.stderr
    assert name in proc.stderr


@pytest.mark.parametrize("base_url", ["http://localhost:8000", "http://127.0.0.1:8000"])
def test_placeholder_allowed_on_localhost(run_python, base_url):
    proc = run_python(
        LOAD, SHISO_BASE_URL=base_url, SHISO_SECRET_KEY=PLACEHOLDERS["SHISO_SECRET_KEY"]
    )
    assert proc.returncode == 0, proc.stderr


def test_placeholder_allowed_in_the_own_network_when_debug_is_on(run_python):
    proc = run_python(
        LOAD,
        SHISO_BASE_URL="http://shiso.lan",
        SHISO_DEBUG="true",
        SHISO_SECRET_KEY=PLACEHOLDERS["SHISO_SECRET_KEY"],
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("base_url", ["http://shiso.lan", "https://shiso.example.com"])
def test_real_secrets_pass_on_any_host(run_python, base_url):
    proc = run_python(LOAD, SHISO_BASE_URL=base_url, SHISO_TRUSTED_PROXY_COUNT="1")
    assert proc.returncode == 0, proc.stderr


def test_file_variable_supplies_a_secret(run_python, tmp_path: Path):
    secret = tmp_path / "secret"
    secret.write_text("file-secret-0123456789\n")
    proc = run_python(LOAD, drop=("SHISO_SECRET_KEY",), SHISO_SECRET_KEY_FILE=str(secret))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "file-secret-0123456789"  # trailing newline removed


def test_plain_variable_wins_over_file_variable(run_python, tmp_path: Path):
    secret = tmp_path / "secret"
    secret.write_text("from-file")
    proc = run_python(LOAD, SHISO_SECRET_KEY_FILE=str(secret))
    assert proc.stdout.strip() == FAKE_ENV["SHISO_SECRET_KEY"]


@pytest.mark.parametrize("content", [None, "  \n"])
def test_missing_or_empty_secret_file_names_the_variable(run_python, tmp_path: Path, content):
    path = tmp_path / "secret"
    if content is not None:
        path.write_text(content)
    proc = run_python(LOAD, drop=("SHISO_SECRET_KEY",), SHISO_SECRET_KEY_FILE=str(path))
    assert proc.returncode != 0
    assert "ImproperlyConfigured" in proc.stderr
    assert "SHISO_SECRET_KEY_FILE" in proc.stderr  # says which file variable was tried
