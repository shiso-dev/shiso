"""P03: role separation on the real dev PostgreSQL (needs deploy/dev/postgres-init applied).

pytest-django connects as shiso_migrate (tests/settings.py); shiso_app is reached explicitly.
"""

import os
import textwrap
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from base.tests.db_roles_helpers import _connect, _manage
from base.tests.db_roles_helpers import migrate_conn as migrate_conn
from base.tests.environment import PLATFORM_DIR


@pytest.fixture
def app_conn() -> Iterator[psycopg.Connection]:
    with _connect("shiso_app", os.environ["SHISO_DB_PASSWORD"]) as conn:
        yield conn


def test_runtime_role_cannot_create_table(app_conn):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute("CREATE TABLE p03_should_not_exist (id integer)")


def test_runtime_role_gets_dml_on_tables_created_by_migrate_role(app_conn, migrate_conn):
    table = f"p03_probe_{uuid.uuid4().hex[:8]}"
    migrate_conn.execute(f"CREATE TABLE {table} (id serial PRIMARY KEY, v text)")
    try:
        app_conn.execute(f"INSERT INTO {table} (v) VALUES ('x')")  # also needs the sequence
        app_conn.execute(f"UPDATE {table} SET v = 'y'")
        assert app_conn.execute(f"SELECT v FROM {table}").fetchall() == [("y",)]
        app_conn.execute(f"DELETE FROM {table}")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_conn.execute(f"ALTER TABLE {table} ADD COLUMN w text")
    finally:
        migrate_conn.execute(f"DROP TABLE {table}")


def test_temporal_role_cannot_connect_to_platform_database():
    with pytest.raises(psycopg.OperationalError, match="permission denied"):
        _connect(os.environ["TEMPORAL_DB_USER"], os.environ["TEMPORAL_DB_PASSWORD"])


def test_migrate_succeeds_on_clean_database_as_migrate_role(migrate_conn):
    db = f"p03_clean_{uuid.uuid4().hex[:8]}"
    migrate_conn.execute(f"CREATE DATABASE {db}")
    try:
        proc = _manage(
            "migrate",
            SHISO_DB_NAME=db,
            SHISO_DB_USER="shiso_migrate",
            SHISO_DB_PASSWORD=os.environ["SHISO_MIGRATE_DB_PASSWORD"],
        )
        assert proc.returncode == 0, proc.stderr
        assert "Applying auth.0001_initial... OK" in proc.stdout
        assert "Applying tenancy.0001_initial... OK" in proc.stdout
    finally:
        migrate_conn.execute(f"DROP DATABASE {db} WITH (FORCE)")


def test_migration_check_passes_for_the_real_project():
    proc = _manage("makemigrations", "--check", "--dry-run")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_migration_check_fails_when_a_model_changes_without_a_migration(tmp_path: Path):
    # A throwaway app (model, empty migrations package) added to INSTALLED_APPS by a settings
    # module that wraps the real one, in a subprocess only. The real project is untouched.
    app = tmp_path / "p03_unmigrated"
    app.mkdir()
    (app / "migrations").mkdir()  # makemigrations skips apps without a migrations package
    (app / "__init__.py").write_text("")
    (app / "migrations" / "__init__.py").write_text("")
    (app / "models.py").write_text(
        textwrap.dedent(
            """
            from django.db import models

            class Thing(models.Model):
                name = models.TextField()

                class Meta:
                    app_label = "p03_unmigrated"
            """
        )
    )
    (tmp_path / "p03_settings.py").write_text(
        "from shiso.settings import *  # noqa: F403\n"
        "INSTALLED_APPS = [*INSTALLED_APPS, 'p03_unmigrated']  # noqa: F405\n"
    )
    proc = _manage(
        "makemigrations",
        "--check",
        "--dry-run",
        DJANGO_SETTINGS_MODULE="p03_settings",
        PYTHONPATH=os.pathsep.join([str(tmp_path), str(PLATFORM_DIR)]),
    )
    assert proc.returncode != 0
    assert "Create model Thing" in proc.stdout


def test_runtime_role_has_query_and_idle_transaction_limits(app_conn):
    # DAT-6 (re-run deploy/dev/postgres-init/02-shiso-roles.sh on an existing server)
    assert app_conn.execute("SHOW statement_timeout").fetchone() == ("30s",)
    assert app_conn.execute("SHOW idle_in_transaction_session_timeout").fetchone() == ("1min",)


def test_migrate_role_has_a_lock_timeout_but_no_query_limit(migrate_conn):
    # DAT-16: a migration waits at most 5 s for a lock, but may run long
    assert migrate_conn.execute("SHOW lock_timeout").fetchone() == ("5s",)
    assert migrate_conn.execute("SHOW statement_timeout").fetchone() == ("0",)
