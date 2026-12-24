"""`apply_modules`: Install, Disable and Delete made real, by hand, as the schema owner (MOD5 1c).

Each test runs the real commands in a subprocess against its own database (a copy of a migrated
template), because Django apps cannot be added to a running process: the point of the part is
that the add-on is there, or gone, at the next start. The browser build is a small stand-in
command (`SHISO_BUNDLE_COMMAND`); a real Vite build was run once by hand (see the evidence).
"""

import os
import shlex
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from django.conf import settings

from base.modules.files import digest

PLATFORM = Path(__file__).resolve().parents[2]
HOST = os.environ.get("SHISO_DB_HOST", "postgres")
PORT = int(os.environ.get("SHISO_DB_PORT", "5432"))
MIGRATE_PASSWORD = os.environ.get("SHISO_MIGRATE_DB_PASSWORD", "")
FAKE_BUILD = shlex.join(
    [
        sys.executable,
        "-c",
        "import sys, pathlib; p = pathlib.Path(sys.argv[1]); p.mkdir(parents=True);"
        " (p / 'index.html').write_text('new bundle')",
        "{out}",
    ]
)

MIGRATION = """
from django.db import migrations, models

class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name="Widget",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False)),
                ("name", models.CharField(max_length=50, unique=True)),
            ],
        ),
    ]
"""
BROKEN = """
from django.db import migrations

def boom(apps, schema_editor):
    raise RuntimeError("the add-on migration is broken")

class Migration(migrations.Migration):
    dependencies = [("widgetry", "0001_initial")]
    operations = [migrations.RunPython(boom)]
"""
DATA = """<odoo>
  <record id="widgetry_first" model="widgetry.Widget"><field name="name">first</field></record>
</odoo>
"""


def make_addon(root: Path, *, broken: bool = False) -> None:
    folder = root / "widgetry"
    folder.mkdir()
    manifest = {
        "name": "widgetry",
        "version": f"{settings.SHISO_SERIES}.1.0.0",
        "summary": "widgetry for tests",
        "author": "The SHISO Authors",
        "license": "LGPL-3.0-only",
        "depends": [],
        "contract": 1,
        "data": ["data/widgetry_data.xml"],
    }
    (folder / "__manifest__.py").write_text(repr(manifest))
    (folder / "__init__.py").write_text("")
    (folder / "apps.py").write_text(
        "from django.apps import AppConfig\n\n\n"
        "class WidgetryConfig(AppConfig):\n    name = 'widgetry'\n"
        "    default_auto_field = 'django.db.models.BigAutoField'\n"
    )
    (folder / "models.py").write_text(
        "from django.db import models\n\n\nclass Widget(models.Model):\n"
        "    name = models.CharField(max_length=50, unique=True)\n"
    )
    (folder / "migrations").mkdir()
    (folder / "migrations" / "__init__.py").write_text("")
    (folder / "migrations" / "0001_initial.py").write_text(MIGRATION)
    if broken:
        (folder / "migrations" / "0002_broken.py").write_text(BROKEN)
    (folder / "data").mkdir()
    (folder / "data" / "widgetry_data.xml").write_text(DATA)


def _connect(dbname: str, user: str = "shiso_migrate", password: str = MIGRATE_PASSWORD):
    return psycopg.connect(
        host=HOST, port=PORT, dbname=dbname, user=user, password=password, autocommit=True
    )


def _drop(name: str) -> None:
    with _connect("shiso_app") as admin:
        try:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        except psycopg.errors.InsufficientPrivilege:
            # FORCE may not end an autovacuum worker; the plain command does, and waits for it.
            admin.execute(f'DROP DATABASE IF EXISTS "{name}"')


class Stack:
    """One database, one add-ons folder, one backup folder, one bundle folder."""

    def __init__(self, tmp_path: Path, template: str):
        self.name = f"shiso_mod5c_{uuid.uuid4().hex[:10]}"
        self.addons = tmp_path / "addons"
        self.addons.mkdir()
        self.backups = tmp_path / "backups"
        self.dist = tmp_path / "web" / "dist"
        self.dist.mkdir(parents=True)
        (self.dist / "index.html").write_text("old bundle")
        self.tmp_path = tmp_path
        with _connect("shiso_app") as admin:
            admin.execute(f'CREATE DATABASE "{self.name}" TEMPLATE "{template}"')

    def env(self, **extra: str) -> dict[str, str]:
        return {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "shiso.settings",  # not pytest's, which forces the owner role
            "SHISO_DB_NAME": self.name,
            "SHISO_DB_USER": "shiso_migrate",
            "SHISO_DB_PASSWORD": MIGRATE_PASSWORD,
            "SHISO_ADDONS_PATH": str(self.addons),
            "SHISO_BACKUP_DIR": str(self.backups),
            "SHISO_WEB_DIST": str(self.dist),
            "SHISO_ASSETS_LIST": str(self.tmp_path / "assets.json"),
            "SHISO_BUNDLE_COMMAND": FAKE_BUILD,
            **extra,
        }

    def manage(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "manage.py", *args],
            cwd=PLATFORM,
            env=self.env(**env),
            capture_output=True,
            text=True,
            timeout=600,
        )

    def apply(self, **env: str) -> subprocess.CompletedProcess[str]:
        return self.manage("apply_modules", SHISO_LOAD_ADDONS="pending", **env)

    def sql(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        with _connect(self.name) as db:
            cursor = db.execute(query, params)
            return cursor.fetchall() if cursor.description else []

    def state(self, name: str = "widgetry") -> tuple[str, str]:
        return self.sql("SELECT state, failure FROM modules_module WHERE name = %s", name)[0]

    def has_table(self, table: str = "widgetry_widget") -> bool:
        return self.sql("SELECT to_regclass(%s)", table)[0][0] is not None

    def loads(self) -> bool:
        """Does the next start (default settings) load the add-on?"""
        done = self.manage(
            "shell",
            "-c",
            "from django.apps import apps; print('LOADED', apps.is_installed('widgetry'))",
        )
        assert done.returncode == 0, done.stderr
        return "LOADED True" in done.stdout

    def waiting(self, state: str, delete_data: bool = False) -> None:
        self.sql(
            "UPDATE modules_module SET state = %s, delete_data = %s, confirmed_files = %s"
            " WHERE name = 'widgetry'",
            state,
            delete_data,
            digest(self.addons / "widgetry"),
        )

    def installed(self) -> None:
        """The add-on installed through the real command, ready for Disable or Delete."""
        make_addon(self.addons)
        assert self.manage("migrate", "--noinput").returncode == 0
        self.waiting("to_install")
        done = self.apply()
        assert done.returncode == 0, done.stderr

    def dumps(self) -> list[Path]:
        return sorted(self.backups.glob("shiso-*-apply.dump"))

    def drop(self) -> None:
        _drop(self.name)


@pytest.fixture(scope="session")
def template_db():
    """A migrated database with the runtime role's grants, copied for each test."""
    name = f"shiso_mod5c_tpl_{os.getpid()}"
    with _connect("shiso_app") as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    with _connect(name) as db:
        db.execute("GRANT USAGE ON SCHEMA public TO shiso_app")
        db.execute(
            "ALTER DEFAULT PRIVILEGES FOR ROLE shiso_migrate IN SCHEMA public "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO shiso_app"
        )
        db.execute(
            "ALTER DEFAULT PRIVILEGES FOR ROLE shiso_migrate IN SCHEMA public "
            "GRANT USAGE, SELECT ON SEQUENCES TO shiso_app"
        )
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "shiso.settings",
        "SHISO_DB_NAME": name,
        "SHISO_DB_USER": "shiso_migrate",
        "SHISO_DB_PASSWORD": MIGRATE_PASSWORD,
        "SHISO_ADDONS_PATH": "",
    }
    done = subprocess.run(
        [sys.executable, "manage.py", "migrate", "--noinput"],
        cwd=PLATFORM,
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert done.returncode == 0, done.stderr
    with _connect(name) as db:  # the audit log is append-only for the runtime role
        db.execute("REVOKE UPDATE, DELETE, TRUNCATE ON audit_auditevent FROM shiso_app")
    yield name
    _drop(name)


@pytest.fixture
def stack(tmp_path, template_db):
    made = Stack(tmp_path, template_db)
    yield made
    made.drop()


# --- (a) Install -------------------------------------------------------------------------


def test_install_makes_the_table_loads_the_data_and_the_next_start_loads_the_add_on(stack):
    make_addon(stack.addons)
    assert stack.manage("migrate", "--noinput").returncode == 0
    assert stack.state() == ("available", "")  # found, not installed: it does not load
    assert not stack.loads()
    stack.waiting("to_install")
    done = stack.apply()
    assert done.returncode == 0, done.stderr
    assert stack.state() == ("installed", "")
    assert stack.has_table()
    assert stack.sql("SELECT name FROM widgetry_widget") == [("first",)]
    assert stack.dumps(), "a backup was taken first"
    assert (stack.dist / "index.html").read_text() == "new bundle"
    assert (stack.dist.parent / "dist.previous" / "index.html").read_text() == "old bundle"
    assert stack.loads()
    assert stack.sql("SELECT count(*) FROM audit_auditevent WHERE action = 'module.applied'") == [
        (1,)
    ]


# --- (b) a failing migration: restore, mark, keep the bundle, audit -------------------------


def test_a_failing_migration_restores_the_database_marks_the_module_and_keeps_the_bundle(stack):
    make_addon(stack.addons, broken=True)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.sql(
        "INSERT INTO accounts_externalid (module, name, model, res_id, noupdate) "
        "VALUES ('marker', 'before', 'x.X', '1', false)"
    )  # written before the run
    stack.waiting("to_install")
    done = stack.apply()
    assert done.returncode != 0
    assert "the add-on migration is broken" in done.stderr
    assert stack.sql("SELECT name FROM accounts_externalid WHERE module = 'marker'") == [
        ("before",)
    ]
    assert not stack.has_table(), "the table 0001 made is gone with the restore"
    state, failure = stack.state()
    assert state == "failed"
    assert "the add-on migration is broken" in failure
    assert (stack.dist / "index.html").read_text() == "old bundle"
    assert not (stack.dist.parent / "dist.new").exists()
    events = stack.sql(
        "SELECT outcome, detail FROM audit_auditevent WHERE action = 'module.apply_failed'"
    )
    assert len(events) == 1 and events[0][0] == "failed"
    assert not stack.loads(), "a failed module is not loaded"


def test_the_restore_keeps_the_runtime_roles_rights(stack):
    make_addon(stack.addons, broken=True)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.waiting("to_install")
    assert stack.apply().returncode != 0
    can = "SELECT has_table_privilege('shiso_app', %s, %s)"
    assert stack.sql(can, "modules_module", "SELECT, UPDATE") == [(True,)]
    assert stack.sql(can, "audit_auditevent", "INSERT") == [(True,)]
    assert stack.sql(can, "audit_auditevent", "UPDATE") == [(False,)]  # still append-only
    assert stack.sql("SELECT has_schema_privilege('shiso_app', 'public', 'USAGE')") == [(True,)]
    stack.sql("CREATE TABLE later (id int)")  # the default privileges still reach the runtime role
    assert stack.sql(can, "later", "SELECT") == [(True,)]


def test_a_failed_bundle_build_restores_the_database_and_leaves_the_old_bundle_and_list(stack):
    make_addon(stack.addons)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.waiting("to_install")
    done = stack.apply(SHISO_BUNDLE_COMMAND="false")
    assert done.returncode != 0 and "did not build" in done.stderr
    assert not stack.has_table()
    assert stack.state()[0] == "failed"
    assert (stack.dist / "index.html").read_text() == "old bundle"
    assert not (stack.tmp_path / "assets.json").exists(), "the list is put back as it was: none"


# --- the files stay the confirmed ones until the end ----------------------------------------


def _shim(tmp_path: Path, program: str, first: str) -> str:
    """A `PATH` on which `program` runs `first` before the real one."""
    folder = tmp_path / "shim"
    folder.mkdir()
    real = shutil.which(program)
    (folder / program).write_text(f'#!/bin/sh\n{first}\nexec {real} "$@"\n')
    (folder / program).chmod(0o755)
    return f"{folder}{os.pathsep}{os.environ['PATH']}"


def test_files_changed_during_the_backup_change_nothing_and_a_later_run_is_free(stack, tmp_path):
    make_addon(stack.addons)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.waiting("to_install")
    edit = f"echo '# more' >> {stack.addons}/widgetry/models.py"
    done = stack.apply(PATH=_shim(tmp_path, "pg_dump", edit))
    assert done.returncode != 0 and "widgetry changed after" in done.stderr
    assert stack.state() == ("to_install", "")
    assert not stack.has_table()
    stack.waiting("to_install")  # confirmed again
    done = stack.apply()
    assert done.returncode == 0, done.stderr


def test_files_changed_during_the_build_are_not_installed(stack):
    make_addon(stack.addons)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.waiting("to_install")
    file = stack.addons / "widgetry" / "models.py"
    edit = f"pathlib.Path({str(file)!r}).open('a').write('# more')"
    python, flag, code, out = shlex.split(FAKE_BUILD)
    build = shlex.join([python, flag, f"{code}; {edit}", out])
    done = stack.apply(SHISO_BUNDLE_COMMAND=build)
    assert done.returncode != 0 and "widgetry changed after" in done.stderr
    assert stack.state()[0] == "failed"
    assert not stack.has_table()
    assert (stack.dist / "index.html").read_text() == "old bundle"


def test_before_migrate_the_apply_step_says_to_run_it(stack):
    make_addon(stack.addons)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.sql("ALTER TABLE modules_module DROP COLUMN confirmed_files")
    done = stack.apply()
    assert done.returncode != 0
    assert "scripts/migrate.sh" in done.stderr
    assert "Cannot read which add-ons are installed" not in done.stderr


def test_the_migration_of_the_confirmed_files_goes_back_and_forward(stack):
    stack.installed()
    for target in (("modules", "0004"), ()):
        done = stack.manage("migrate", *target, "--noinput")
        assert done.returncode == 0, done.stderr
        assert stack.state() == ("installed", "")
    assert stack.loads()


def test_a_folder_beside_the_add_ons_does_not_run_while_shiso_asks_what_is_installed(stack):
    make_addon(stack.addons)
    folder = stack.addons / "psycopg_c"  # psycopg tries to import it, and it is not installed here
    folder.mkdir()
    (folder / "__init__.py").write_text(
        "import pathlib\npathlib.Path(__file__).with_name('ran').write_text('')\n"
        "raise ImportError\n"
    )
    done = stack.manage("check")
    assert done.returncode == 0, done.stderr
    assert not (folder / "ran").exists()


# --- (c) Delete -----------------------------------------------------------------------------


def test_delete_drops_the_tables_and_rows_after_a_backup(stack):
    stack.installed()
    before = stack.dumps()
    assert stack.sql("SELECT count(*) FROM accounts_externalid WHERE module = 'widgetry'") == [(1,)]
    stack.waiting("to_uninstall", delete_data=True)
    done = stack.apply()
    assert done.returncode == 0, done.stderr
    assert not stack.has_table()
    assert stack.sql("SELECT count(*) FROM accounts_externalid WHERE module = 'widgetry'") == [(0,)]
    assert stack.sql("SELECT count(*) FROM django_migrations WHERE app = 'widgetry'") == [(0,)]
    assert stack.state() == ("available", "")
    taken = [d for d in stack.dumps() if d not in before]
    assert len(taken) == 1, "a backup was taken before the delete"
    listing = subprocess.run(
        ["pg_restore", "--list", str(taken[0])], capture_output=True, text=True
    ).stdout
    assert "widgetry_widget" in listing, "the backup still holds what was deleted"
    assert not stack.loads()


# --- (d) one run at a time ------------------------------------------------------------------


def test_a_second_apply_while_one_runs_is_refused(stack):
    make_addon(stack.addons)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.waiting("to_install")
    with _connect(stack.name) as other:
        other.execute("SELECT pg_advisory_lock(hashtext('shiso.apply_modules'))")  # a run, going
        done = stack.apply()
    assert done.returncode != 0
    assert "already running" in done.stderr
    assert stack.state() == ("to_install", "")
    assert not stack.has_table()
    assert not stack.dumps()


# --- (e) Disable -----------------------------------------------------------------------------


def test_disable_stops_loading_at_the_next_start_and_keeps_the_tables(stack):
    stack.installed()
    assert stack.loads()
    stack.waiting("to_uninstall")
    done = stack.apply()
    assert done.returncode == 0, done.stderr
    assert stack.state() == ("available", "")
    assert stack.has_table()
    assert stack.sql("SELECT name FROM widgetry_widget") == [("first",)]
    assert not stack.loads()


# --- refusals before anything changes ---------------------------------------------------------


def test_too_little_free_space_refuses_before_any_change(stack):
    make_addon(stack.addons)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.waiting("to_install")
    done = stack.apply(SHISO_BACKUP_MIN_FREE_MB="999999999")
    assert done.returncode != 0 and "free" in done.stderr
    assert stack.state() == ("to_install", "") and not stack.has_table()


def test_files_changed_after_the_confirmation_refuse_the_run_before_their_code_runs(stack):
    make_addon(stack.addons)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.waiting("to_install")
    apps = stack.addons / "widgetry" / "apps.py"
    apps.write_text(f"open({str(stack.tmp_path / 'ran')!r}, 'w')\n" + apps.read_text())
    done = stack.apply()
    assert done.returncode != 0 and "the files of widgetry changed" in done.stderr
    assert not (stack.tmp_path / "ran").exists()
    assert stack.state() == ("to_install", "")
    assert not stack.dumps() and not stack.has_table()


def test_the_runtime_role_is_refused(stack):
    make_addon(stack.addons)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.waiting("to_install")
    done = stack.apply(SHISO_DB_USER="shiso_app", SHISO_DB_PASSWORD=os.environ["SHISO_DB_PASSWORD"])
    assert done.returncode != 0 and "owns the schema" in done.stderr
    assert stack.state() == ("to_install", "")


def test_an_unfinished_earlier_run_blocks_the_next_one(stack):
    make_addon(stack.addons)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.waiting("to_install")
    stack.backups.mkdir()
    (stack.backups / "apply-unfinished").write_text("/somewhere/old.dump")
    done = stack.apply()
    assert done.returncode != 0 and "did not finish" in done.stderr
    assert not stack.has_table()


def test_a_dependency_that_went_missing_refuses_before_the_backup(stack):
    make_addon(stack.addons)
    assert stack.manage("migrate", "--noinput").returncode == 0
    stack.sql("UPDATE modules_module SET depends = '[\"ghost\"]' WHERE name = 'widgetry'")
    stack.waiting("to_install")
    done = stack.apply()
    assert done.returncode != 0 and "ghost" in done.stderr
    assert not stack.dumps() and not stack.has_table()


# --- the start reads the installed list from the database ---------------------------------------


def test_the_start_loads_core_only_on_an_empty_database_and_refuses_when_it_cannot_ask(stack):
    make_addon(stack.addons)
    with _connect("shiso_app") as admin:
        admin.execute(f'CREATE DATABASE "{stack.name}_empty"')
    try:
        empty = stack.manage("check", SHISO_DB_NAME=f"{stack.name}_empty")
        assert empty.returncode == 0, empty.stderr  # no table yet: core only, no add-on
        # `manage.py check` swallows a settings error, so import the settings module itself
        down = subprocess.run(
            [sys.executable, "-c", "import shiso.settings"],
            cwd=PLATFORM,
            env=stack.env(SHISO_DB_HOST="nowhere.invalid"),
            capture_output=True,
            text=True,
            timeout=600,
        )
        assert down.returncode != 0
        assert "Cannot read which add-ons are installed" in down.stderr
    finally:
        with _connect("shiso_app") as admin:
            admin.execute(f'DROP DATABASE "{stack.name}_empty"')
