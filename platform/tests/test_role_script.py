"""The runtime role's rights after the role script, on a database set up as an install is (the
script, the migrations, the script again): read and write everywhere, except that the rows of the
append-only tables may be added and read, never changed or removed, and an operation, its tasks and
approvals never removed. And how the script itself uses the superuser's rights and the passwords.

Needs what `test_prune_role.py` needs."""

import os
import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest

from base.tests.db_roles_helpers import _manage
from base.tests.db_roles_helpers import migrate_conn as migrate_conn
from tests.test_prune_role import APPEND_ONLY, NOT_REMOVED, ROLES, apply_roles, psql_env, run_script

RIGHTS = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")


@pytest.fixture
def database(migrate_conn: psycopg.Connection) -> Iterator[str]:
    name = f"roles_{uuid.uuid4().hex[:8]}"
    migrate_conn.execute(f"CREATE DATABASE {name}")
    try:
        apply_roles(name)
        migrate(name)
        yield name
    finally:
        # as the superuser: the owner may not end a superuser's session that is still closing
        with superuser("postgres") as conn:
            conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture(scope="module")
def migrated_by_superuser() -> Iterator[str]:
    """What a first `migrate` run as the superuser leaves: every object is the superuser's."""
    with superuser("postgres") as conn:
        name = f"roles_{uuid.uuid4().hex[:8]}"
        conn.execute(f"CREATE DATABASE {name}")
        try:
            migrate(name, user=superuser_login())
            yield name
        finally:
            conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


@contextmanager
def copy_of(template: str) -> Iterator[str]:
    name = f"roles_{uuid.uuid4().hex[:8]}"
    with superuser("postgres") as conn:
        conn.execute(f"CREATE DATABASE {name} TEMPLATE {template}")
        try:
            yield name
        finally:
            conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


def migrate(name: str, *args: str, user: tuple[str, str] | None = None) -> None:
    login, password = user or ("shiso_migrate", os.environ["SHISO_MIGRATE_DB_PASSWORD"])
    done = _manage(
        "migrate", *args, SHISO_DB_NAME=name, SHISO_DB_USER=login, SHISO_DB_PASSWORD=password
    )
    assert done.returncode == 0, done.stderr


def owner(name: str) -> psycopg.Connection:
    return connect(name, "shiso_migrate", os.environ["SHISO_MIGRATE_DB_PASSWORD"])


def superuser_login() -> tuple[str, str]:
    env = os.environ
    return (
        env.get("PGUSER") or env["POSTGRES_USER"],
        env.get("PGPASSWORD") or env["POSTGRES_PASSWORD"],
    )


def superuser(name: str) -> psycopg.Connection:
    return connect(name, *superuser_login())


def connect(name: str, user: str, password: str) -> psycopg.Connection:
    return psycopg.connect(
        host=os.environ["SHISO_DB_HOST"],
        port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname=name,
        user=user,
        password=password,
        autocommit=True,
    )


def wrong_rights(name: str) -> dict[str, set[str]]:
    """Table or partition -> the runtime role's rights, for each that differs from the list."""
    with owner(name) as conn:
        rows = conn.execute(
            "SELECT c.relname, coalesce(p.relname, c.relname),"
            " array(SELECT r FROM unnest(%s::text[]) r"
            "       WHERE has_table_privilege('shiso_app', c.oid, r))"
            " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " LEFT JOIN pg_inherits i ON i.inhrelid = c.oid"
            " LEFT JOIN pg_class p ON p.oid = i.inhparent"
            " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')",
            [list(RIGHTS)],
        ).fetchall()
    assert {*APPEND_ONLY, *NOT_REMOVED} <= {table for table, _, _ in rows}
    return {t: set(held) for t, listed_as, held in rows if set(held) != listed_rights(listed_as)}


def listed_rights(table: str) -> set[str]:
    if table in APPEND_ONLY:
        return {"SELECT", "INSERT"}
    return set(RIGHTS[:4]) - ({"DELETE"} if table in NOT_REMOVED else set())


def test_the_runtime_roles_rights_are_the_listed_ones_after_the_script_runs_again(database):
    assert wrong_rights(database) == {}
    apply_roles(database)
    assert wrong_rights(database) == {}


def test_migrating_settles_a_database_that_holds_more_rights_than_that(database):
    with owner(database) as conn:
        for (table,) in conn.execute(
            "SELECT relname FROM pg_class WHERE relkind IN ('r', 'p')"
            " AND (relname = 'agents_agenttaskresult' OR relname LIKE 'monitoring\\_sample%%')"
        ).fetchall():
            conn.execute(f"GRANT UPDATE, DELETE, TRUNCATE ON {table} TO shiso_app")
    assert "agents_agenttaskresult" in wrong_rights(database)

    migrate(database, "monitoring", "0003_channels")
    migrate(database, "monitoring")

    assert wrong_rights(database) == {}


def test_the_script_runs_the_owners_functions_as_the_owner_only(database):
    """The superuser of the script never runs code the schema owner wrote."""
    with owner(database) as conn:
        conn.execute("CREATE TABLE ran_as (name text)")
        conn.execute(
            "CREATE OR REPLACE FUNCTION shiso_prune_grants() RETURNS void LANGUAGE sql"
            " AS $$ INSERT INTO public.ran_as VALUES (current_user) $$"
        )
        for extra in ("", ", text", ", text, name", ", text, name, name"):
            conn.execute(
                f"CREATE FUNCTION public.format(text, regclass{extra}) RETURNS text"
                " LANGUAGE sql AS $$ INSERT INTO public.ran_as VALUES (current_user);"
                " SELECT NULL::text $$"
            )

    apply_roles(database)

    with owner(database) as conn:
        assert conn.execute("SELECT DISTINCT name FROM ran_as").fetchall() == [("shiso_migrate",)]


def test_objects_a_superuser_made_become_the_owners(database):
    made = "SELECT proowner::regrole::text FROM pg_proc WHERE proname = 'shiso_keep_audit'"
    with superuser(database) as conn:
        conn.execute("ALTER FUNCTION shiso_keep_audit() OWNER TO CURRENT_USER")
        assert conn.execute(made).fetchone() != ("shiso_migrate",)

    apply_roles(database)

    with owner(database) as conn:
        assert conn.execute(made).fetchone() == ("shiso_migrate",)


def not_the_owners(name: str) -> list[str]:
    with owner(name) as conn:
        rows = conn.execute(
            "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace"
            " AND relkind IN ('r', 'p', 'v', 'S') AND relowner <> 'shiso_migrate'::regrole"
        ).fetchall()
    return sorted(table for (table,) in rows)


def test_an_install_the_superuser_migrated_gives_every_right_after_the_script(
    migrated_by_superuser,
):
    with copy_of(migrated_by_superuser) as name:
        apply_roles(name)
        assert not_the_owners(name) == [] and wrong_rights(name) == {}
        with connect(name, "shiso_prune", os.environ["SHISO_TEST_PRUNE_DB_PASSWORD"]) as prune:
            prune.execute("SELECT shiso_prune_create_partition('monitoring_sample', current_date)")


def test_an_older_database_the_superuser_migrated_can_be_upgraded(migrated_by_superuser):
    """Older: without the keep rules and all that builds on them."""
    with copy_of(migrated_by_superuser) as name:
        migrate(name, "audit", "0004_client_link_without_constraint", user=superuser_login())
        apply_roles(name)
        migrate(name)
        assert not_the_owners(name) == [] and wrong_rights(name) == {}


def too_many_rights(name: str) -> dict[str, set[str]]:
    return {t: held for t, held in wrong_rights(name).items() if held - listed_rights(t)}


def test_the_script_stopped_at_any_step_gives_no_extra_right_and_works_when_run_again(
    tmp_path: Path, migrated_by_superuser
):
    """After each step in turn the server ends the connection, as when somebody stops the script."""
    lines = ROLES.read_text("utf-8").splitlines(keepends=True)
    sql, steps = False, []
    for number, line in enumerate(lines):
        if line.rstrip() == "SQL":
            sql = False
        elif sql and line.rstrip().endswith((";", "\\gexec")):
            steps.append(number + 1)
        elif line.rstrip().endswith("<<'SQL'"):
            sql = True
    assert len(steps) > 20
    stopped = tmp_path / "stopped.sh"
    for step in steps:
        stop = "SELECT pg_terminate_backend(pg_backend_pid());\n"
        stopped.write_text("".join([*lines[:step], stop, *lines[step:]]), "utf-8")
        with copy_of(migrated_by_superuser) as name:
            with pytest.raises(AssertionError, match="terminating connection"):
                run_script(stopped, psql_env(name))
            assert too_many_rights(name) == {}, lines[step - 1]
            apply_roles(name)
            assert wrong_rights(name) == {}, lines[step - 1]


def test_the_script_gives_up_on_a_table_in_use_and_changes_nothing(
    tmp_path: Path, migrated_by_superuser
):
    at_most = tmp_path / "at-most.sh"
    at_most.write_text(f"exec timeout 20 sh {ROLES}\n", "utf-8")
    with copy_of(migrated_by_superuser) as name, superuser(name) as reader:
        before = wrong_rights(name)
        with reader.transaction():
            reader.execute("SELECT 1 FROM monitoring_delivery")
            with pytest.raises(AssertionError, match="lock timeout"):
                run_script(at_most, psql_env(name))
            assert wrong_rights(name) == before


@pytest.mark.parametrize(
    "script", [ROLES, ROLES.with_name("01-databases.sh")], ids=lambda p: p.stem
)
def test_a_script_shows_no_password_to_the_process_list_or_the_server_log(tmp_path: Path, script):
    """A `psql` in front of the real one keeps the arguments and the input of each call."""
    real = shutil.which("psql")
    (tmp_path / "psql").write_text(
        f'#!/bin/sh\necho "$@" >> "{tmp_path}/arguments"\n'
        f'cat > "{tmp_path}/input.$$"\nexec {real} "$@" < "{tmp_path}/input.$$"\n',
        encoding="utf-8",
    )
    (tmp_path / "psql").chmod(0o755)
    env = psql_env() | {"PATH": f"{tmp_path}:{os.environ['PATH']}"}
    run_script(script, env)

    secrets = [v for k, v in env.items() if k.endswith("PASSWORD") and v]
    arguments = (tmp_path / "arguments").read_text("utf-8")
    assert secrets and not [s for s in secrets if s in arguments]
    with_password = [
        text
        for text in (p.read_text("utf-8") for p in tmp_path.glob("input.*"))
        if "PASSWORD" in text
    ]
    assert with_password
    for text in with_password:
        before = text[: text.index("PASSWORD")]
        assert "log_min_error_statement = panic" in before and "log_statement = 'none'" in before
        assert "log_min_duration_sample = -1" in before
        assert "log_transaction_sample_rate = 0" in before
