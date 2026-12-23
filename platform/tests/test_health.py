import importlib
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


@pytest.fixture(autouse=True)
def fresh_health():
    importlib.reload(health)  # forget any migration answer kept from an earlier test


@pytest.mark.django_db
def test_readyz_ready_with_database_and_migrations_only(client):
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {"database": "ok", "migrations": "ok"}}


@pytest.mark.django_db
def test_readyz_stays_ready_when_temporal_is_down(client):
    with mock.patch.object(socket, "create_connection", side_effect=OSError("down")) as connect:
        response = client.get("/readyz")
    assert response.status_code == 200
    assert "temporal" not in response.json()["checks"]
    connect.assert_not_called()  # the web tier only writes to the outbox


def test_health_module_has_no_temporal_check():
    assert not hasattr(health, "_check_temporal")
    assert not hasattr(health, "TEMPORAL_TIMEOUT")


@pytest.mark.django_db
def test_readyz_failure_is_logged_without_leaking_detail(client, caplog):
    boom = OSError("cannot reach db.internal token=sekrit")
    with mock.patch.object(health, "_check_database", side_effect=boom):
        with caplog.at_level(logging.WARNING, logger="shiso.health"):
            response = client.get("/readyz")
    assert response.status_code == 503
    assert "sekrit" not in response.content.decode()
    assert "readiness check database failed" in caplog.text


@pytest.mark.django_db
def test_readyz_builds_the_migration_plan_at_most_once(client):
    with mock.patch.object(MigrationExecutor, "migration_plan", return_value=[]) as plan:
        statuses = [client.get("/readyz").status_code for _ in range(3)]
    assert statuses == [200, 200, 200]
    assert plan.call_count <= 1


@pytest.mark.django_db
def test_readyz_unapplied_migrations_listed_and_rechecked_until_applied(client):
    with mock.patch.object(MigrationExecutor, "migration_plan", return_value=[("a", False)]):
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "failing": ["migrations"]}
    with mock.patch.object(MigrationExecutor, "migration_plan", return_value=[]):
        assert client.get("/readyz").status_code == 200  # only a good answer is kept


def test_scrub_removes_secrets(settings, monkeypatch):
    settings.SECRET_KEY = "k-secret"
    monkeypatch.setitem(settings.DATABASES["default"], "PASSWORD", "pw-secret")
    assert scrub_secrets("a k-secret b pw-secret") == "a *** b ***"


@pytest.mark.integration
@pytest.mark.django_db
def test_readyz_ready_against_real_postgres(client):
    response = client.get("/readyz")
    assert response.status_code == 200, response.content
    assert response.json()["checks"] == {"database": "ok", "migrations": "ok"}
