"""MR5: running for real behind a proxy, with a pooled database and a production web server.

Settings are read in a fresh interpreter with a chosen environment (no real proxy involved).
"""

import json
import subprocess
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from base.tests.environment import PLATFORM_DIR

RunPython = Callable[..., subprocess.CompletedProcess[str]]
REPO = PLATFORM_DIR.parent
REAL_KEY = "MTExMTExMTExMTExMTExMTExMTExMTExMTExMTExMTE="  # valid, non-placeholder Fernet key
HTTPS = {
    "SHISO_BASE_URL": "https://shiso.example",
    "SHISO_MFA_ENCRYPTION_KEY": REAL_KEY,
    "SHISO_TRUSTED_PROXY_COUNT": "1",
}

CLIENT_IP = """
import django; django.setup()
from django.test import RequestFactory
from allauth.core.internal.httpkit import get_client_ip
req = RequestFactory().get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR={xff!r})
print(get_client_ip(req))
"""

DUMP = """
import json, django; django.setup()
from django.conf import settings as s
print(json.dumps({
    "csrf": list(s.CSRF_TRUSTED_ORIGINS),
    "ssl_header": s.SECURE_PROXY_SSL_HEADER,
    "hsts": s.SECURE_HSTS_SECONDS,
    "options": s.DATABASES["default"]["OPTIONS"],
    "conn_max_age": s.DATABASES["default"].get("CONN_MAX_AGE", 0),
}))
"""


def _settings(run_python: RunPython, **env: str) -> dict[str, Any]:
    proc = run_python(DUMP, **env)
    assert proc.returncode == 0, proc.stderr
    got: dict[str, Any] = json.loads(proc.stdout.splitlines()[-1])
    return got


def _client_ip(run_python: RunPython, xff: str, **env: str) -> str:
    proc = run_python(CLIENT_IP.format(xff=xff), **env)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.splitlines()[-1]


# SEC-4: the client address ------------------------------------------------------------------


def test_forwarded_for_is_ignored_when_no_proxy_is_trusted(run_python):
    assert _client_ip(run_python, "6.6.6.6") == "10.0.0.1"


def test_forged_leading_entry_is_ignored_behind_one_trusted_proxy(run_python):
    # The client sent "6.6.6.6"; the one trusted proxy appended the address it really saw.
    ip = _client_ip(run_python, "6.6.6.6, 203.0.113.5", SHISO_TRUSTED_PROXY_COUNT="1")
    assert ip == "203.0.113.5"


def test_two_trusted_proxies_pick_the_second_entry_from_the_right(run_python):
    xff = "6.6.6.6, 203.0.113.5, 10.1.1.1"
    assert _client_ip(run_python, xff, SHISO_TRUSTED_PROXY_COUNT="2") == "203.0.113.5"


def test_request_without_forwarded_for_uses_the_socket_address(run_python):
    assert _client_ip(run_python, "", SHISO_TRUSTED_PROXY_COUNT="1") == "10.0.0.1"


@pytest.mark.parametrize("value", ["many", "-1", "1.5"])
def test_bad_proxy_count_names_the_variable(run_python, value):
    proc = run_python(DUMP, SHISO_TRUSTED_PROXY_COUNT=value)
    assert proc.returncode != 0
    assert "SHISO_TRUSTED_PROXY_COUNT" in proc.stderr


# SEC-4 / AR47: https base URL ----------------------------------------------------------------


def test_https_base_url_sets_csrf_origin_proxy_header_and_hsts(run_python):
    got = _settings(run_python, **HTTPS)
    assert got["csrf"] == ["https://shiso.example"]
    assert got["ssl_header"] == ["HTTP_X_FORWARDED_PROTO", "https"]
    assert got["hsts"] > 0


def test_https_base_url_without_a_trusted_proxy_trusts_no_proxy_header(run_python):
    got = _settings(run_python, **HTTPS | {"SHISO_TRUSTED_PROXY_COUNT": "0"})
    assert got["ssl_header"] is None
    assert got["csrf"] == ["https://shiso.example"]


def test_https_base_url_keeps_a_port_in_the_csrf_origin(run_python):
    got = _settings(run_python, **HTTPS | {"SHISO_BASE_URL": "https://shiso.example:8443"})
    assert got["csrf"] == ["https://shiso.example:8443"]


def test_plain_http_base_url_trusts_no_proxy_header_and_sends_no_hsts(run_python):
    got = _settings(run_python, SHISO_BASE_URL="http://localhost:8000")
    assert got["csrf"] == []
    assert got["ssl_header"] is None
    assert got["hsts"] == 0


# DAT-3: pool, production web server -----------------------------------------------------------


def test_database_uses_djangos_pool_and_keeps_the_fast_connect_timeout(run_python):
    options = _settings(run_python)["options"]
    assert options["connect_timeout"] == 2
    assert isinstance(options["pool"], dict)
    assert 1 <= options["pool"]["min_size"] <= options["pool"]["max_size"]


def test_pool_and_persistent_connections_are_not_mixed(run_python):
    assert _settings(run_python)["conn_max_age"] == 0  # Django refuses both together


def test_pool_size_comes_from_one_environment_value(run_python):
    options = _settings(run_python, SHISO_DB_POOL_MAX_SIZE="7")["options"]
    assert options["pool"]["max_size"] == 7


@pytest.mark.parametrize("value", ["0", "-3", "lots"])
def test_bad_pool_size_names_the_variable(run_python, value):
    proc = run_python(DUMP, SHISO_DB_POOL_MAX_SIZE=value)
    assert proc.returncode != 0
    assert "SHISO_DB_POOL_MAX_SIZE" in proc.stderr


def test_pool_and_gunicorn_are_declared_dependencies():
    deps = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["dependencies"]
    assert any(d.startswith("psycopg[") and "pool" in d.split("]")[0] for d in deps), deps
    assert any(d.startswith("gunicorn") for d in deps), deps


def test_production_compose_runs_gunicorn_behind_the_proxy_settings():
    text = (REPO / "deploy" / "prod" / "compose.yaml").read_text()
    assert "gunicorn" in text
    assert "runserver" not in text
    assert "SHISO_TRUSTED_PROXY_COUNT" in text


# DAT-6, DAT-16: role limits in the role script (applied to a real server in test_db_roles) -----


def _roles_script() -> str:
    return Path(REPO / "deploy/dev/postgres-init/02-shiso-roles.sh").read_text()


def test_role_script_limits_runtime_queries_and_idle_transactions():
    script = _roles_script()
    assert "ALTER ROLE shiso_app SET statement_timeout = '30s'" in script
    assert "ALTER ROLE shiso_app SET idle_in_transaction_session_timeout = '60s'" in script


def test_role_script_gives_only_the_migrate_role_a_lock_timeout():
    script = _roles_script()
    assert "ALTER ROLE shiso_migrate SET lock_timeout = '5s'" in script
    assert "ALTER ROLE shiso_migrate SET statement_timeout" not in script
    assert "ALTER ROLE shiso_app SET lock_timeout" not in script
