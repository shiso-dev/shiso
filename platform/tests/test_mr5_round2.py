"""MR5 round 2: the compose file leaves the operator's .env alone, a database outage fails fast,
and prune commands are not cut at the runtime role's 30 s."""

import re
import subprocess
from types import SimpleNamespace
from typing import Any, cast

import yaml
from django.conf import settings
from django.db import connections

from base import scheduling
from base.runner import prune_activities, worker
from base.tests.environment import PLATFORM_DIR
from workflows.tests.worker_fakes import FakeClient, run_serve

REPO = PLATFORM_DIR.parent
COMPOSE = REPO / "deploy" / "prod" / "compose.yaml"
READYZ = """
import django; django.setup()
import time
from django.test import RequestFactory
from shiso.health import readyz
start = time.monotonic()
status = readyz(RequestFactory().get("/readyz")).status_code
print(status, time.monotonic() - start)
"""


def test_pool_gives_up_within_seconds_so_readyz_fails_fast():
    pool = cast(Any, settings).DATABASES["default"]["OPTIONS"]["pool"]
    assert pool["timeout"] == 2  # psycopg_pool's default is 30 s


def test_worker_pool_holds_a_connection_per_activity_thread_plus_one(settings, monkeypatch):
    # wait_task keeps its connection through its sleep, so every slot can hold one at once.
    settings.SHISO_WORKER_ACTIVITY_SLOTS = 13
    pool = connections["default"].settings_dict["OPTIONS"]["pool"]
    monkeypatch.setitem(pool, "max_size", 3)
    (built,) = run_serve(worker, monkeypatch, FakeClient())
    assert pool["max_size"] >= built.kwargs["activity_executor"]._max_workers + 1


def test_readyz_answers_503_within_seconds_when_the_database_is_down(run_python):
    proc = run_python(READYZ, SHISO_DB_HOST="127.0.0.1", SHISO_DB_PORT="1")
    assert proc.returncode == 0, proc.stderr
    status, seconds = proc.stdout.splitlines()[-1].split()
    assert status == "503"
    assert float(seconds) < 5  # the pool alone waited 30 s


def test_prod_compose_does_not_override_the_operators_env_file():
    # `environment:` beats `env_file:`: a setting of the operator that stood there would silently
    # win, and so would a variable of the shell that runs compose. So it gives a value to SHISO's
    # own wiring only, by name; every other name it writes is a secret's, and empty.
    services = yaml.safe_load(COMPOSE.read_text("utf-8"))["services"]
    written = [item for s in services.values() for item in s.get("environment", {}).items()]
    assert not [name for name, value in written if "$" in str(value)]
    wiring = {"SHISO_DB_HOST", "SHISO_DB_PORT", "SHISO_DB_NAME", "SHISO_DB_USER",
              "SHISO_TEMPORAL_ADDRESS", "SHISO_FILESTORE_DIR", "SHISO_WEB_DIST",
              "SHISO_STATIC_ROOT", "SHISO_GIT_SERVICE",
              "SHISO_DB_PASSWORD_FILE", "SHISO_VAULT_KEYS_FILE", "SHISO_MFA_ENCRYPTION_KEY_FILE",
              "SHISO_SECRET_KEY_FILE", "SHISO_IDEMPOTENCY_KEYS_FILE",
              "SHISO_PRUNE_DB_PASSWORD_FILE", "SHISO_RECOVERY_KEY_FILE",
              "POSTGRES_PASSWORD_FILE", "POSTGRES_INITDB_ARGS", "PGDATA", "PGHOST",
              "POSTGRES_USER", "BIND_ON_IP", "TEMPORAL_SERVER_CONFIG_FILE_PATH",
              "TEMPORAL_ALLOW_NO_AUTH", "TEMPORAL_DB_USER", "TEMPORAL_ADDRESS", "HOME",
              "USER"}  # fmt: skip
    assert {name for name, value in written if value != ""} == wiring
    assert all(re.search("PASSWORD|_KEY", name) for name, value in written if value == "")


def test_prod_compose_has_no_hard_coded_worker_count():
    assert "--workers" not in COMPOSE.read_text()  # gunicorn reads WEB_CONCURRENCY from .env


def test_pool_wording_names_every_process_and_temporal():
    example = (REPO / ".env.example").read_text()
    assert re.search(r"run_worker.*dispatcher", example, re.S)
    assert "Temporal" in example


def test_prune_command_runs_without_the_statement_limit(monkeypatch):
    seen = {}

    def fake_run(argv, env, **kwargs):
        seen.update(env)
        return SimpleNamespace(returncode=0, stdout="0\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    job = next(j for j in scheduling.prune_jobs() if j.command == "prune_agent_nonces")
    prune_activities._execute(job, {})
    assert seen["PGOPTIONS"] == "-c statement_timeout=0"
