import json
import logging
import socket
from unittest import mock

import pytest
from django.db.migrations.executor import MigrationExecutor

from base.audit.redaction import scrub_secrets
from shiso import health

DB_DOWN_CODE = """
import json, django
django.setup()
from django.test import Client
c = Client(SERVER_NAME="localhost")
h, r = c.get("/healthz"), c.get("/readyz")
print(json.dumps([h.status_code, h.json(), r.status_code, r.json()]))
"""


def test_healthz_ok_and_readyz_names_database_when_db_is_down(run_python):
    """Real startup in a fresh process with an unresolvable database host."""
    proc = run_python(DB_DOWN_CODE)
    assert proc.returncode == 0, proc.stderr
    h_code, h_body, r_code, r_body = json.loads(proc.stdout.splitlines()[-1])
    assert (h_code, h_body) == (200, {"status": "ok"})
    assert r_code == 503
    assert r_body["status"] == "not_ready"
    assert "database" in r_body["failing"]
    assert "migrations" not in r_body["failing"]  # cannot be inspected without a database


def test_healthz_touches_nothing_external(client):
    # no `db` fixture: any query would raise
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_post_not_allowed(client):
    assert client.post("/healthz").status_code == 405


@pytest.fixture
def temporal_ok():
    with mock.patch.object(health, "_check_temporal"):
        yield


@pytest.mark.django_db
def test_readyz_ready_with_database_and_mocked_temporal(client, temporal_ok):
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"database": "ok", "migrations": "ok", "temporal": "ok"},
    }


@pytest.mark.django_db
def test_readyz_temporal_down_lists_temporal_without_leaking_detail(client, caplog):
    boom = OSError("cannot reach temporal.internal:7233 token=sekrit")
    with mock.patch.object(socket, "create_connection", side_effect=boom):
        with caplog.at_level(logging.WARNING, logger="shiso.health"):
            response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "failing": ["temporal"]}
    assert "sekrit" not in response.content.decode()
    assert "readiness check temporal failed" in caplog.text


@pytest.mark.django_db
def test_readyz_passes_timeout_to_temporal_connect(client):
    with mock.patch.object(socket, "create_connection", side_effect=TimeoutError) as connect:
        response = client.get("/readyz")
    assert connect.call_args.kwargs["timeout"] == health.TEMPORAL_TIMEOUT
    assert response.status_code == 503
    assert response.json()["failing"] == ["temporal"]


def test_web_process_does_not_load_temporalio(run_python):
    """The temporalio native runtime crashed web processes at exit; /readyz must not import it."""
    code = (
        "import sys, django; django.setup();"
        "from django.test import Client; Client(SERVER_NAME='localhost').get('/readyz');"
        "print('temporalio' in sys.modules)"
    )
    proc = run_python(code)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines()[-1] == "False"


@pytest.mark.parametrize(
    ("address", "expected"),
    [("temporal:7233", ("temporal", 7233)), ("[::1]:7233", ("::1", 7233))],
)
def test_temporal_address_parsing(settings, address, expected):
    settings.TEMPORAL_ADDRESS = address
    with mock.patch.object(socket, "create_connection") as connect:
        health._check_temporal()
    assert connect.call_args.args[0] == expected


@pytest.mark.django_db
def test_readyz_unapplied_migrations_listed(client, temporal_ok):
    with mock.patch.object(MigrationExecutor, "migration_plan", return_value=[("a", False)]):
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "failing": ["migrations"]}


def test_scrub_removes_secrets(settings, monkeypatch):
    settings.SECRET_KEY = "k-secret"
    monkeypatch.setitem(settings.DATABASES["default"], "PASSWORD", "pw-secret")
    assert scrub_secrets("a k-secret b pw-secret") == "a *** b ***"


@pytest.mark.integration
@pytest.mark.django_db
def test_readyz_ready_against_real_postgres_and_temporal(client):
    response = client.get("/readyz")
    assert response.status_code == 200, response.content
    assert response.json()["checks"] == {"database": "ok", "migrations": "ok", "temporal": "ok"}
