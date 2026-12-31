"""scripts/check_upgrade.py notices what an upgrade did to the data of a database.

Two small databases of this file's own stand for the one before and after the upgrade. Each change
is made in a transaction on the second one and rolled back. The whole run of the script, from an
old SHISO to the current one, is CI's job `upgrade`.
"""

import importlib.util
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.test_compare_schema import connect

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_upgrade.py"
TABLES = """
CREATE TABLE person (id serial PRIMARY KEY, name text NOT NULL, note text);
CREATE TABLE line (word text);
CREATE TABLE sample (at date NOT NULL, value integer) PARTITION BY RANGE (at);
CREATE TABLE sample_default PARTITION OF sample DEFAULT;
INSERT INTO person (name, note) VALUES ('Ada', 'first'), ('Grace', NULL);
INSERT INTO line VALUES ('a'), ('a');
INSERT INTO sample VALUES ('2026-01-01', 1);
"""
DEFAULTS = {("person", "colour"): "green"}


def load() -> Any:
    spec = importlib.util.spec_from_file_location("check_upgrade", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_upgrade = load()


@pytest.fixture(scope="module")
def databases() -> Iterator[tuple[str, str]]:
    import os

    stem = f"{os.environ['SHISO_DB_NAME']}_upg_{uuid.uuid4().hex[:8]}"
    names = (f"{stem}_a", f"{stem}_b")
    with connect("shiso_app", autocommit=True) as admin:
        try:
            for name in names:
                admin.execute(f'CREATE DATABASE "{name}"')
                with connect(name, autocommit=True) as connection:
                    connection.execute(TABLES)
            yield names
        finally:
            for name in names:
                admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def pair(databases) -> Iterator[tuple[psycopg.Connection, psycopg.Connection]]:
    old, new = (connect(name, autocommit=False) for name in databases)
    try:
        yield old, new
    finally:
        for connection in (old, new):
            connection.rollback()
            connection.close()


def found(pair: tuple[psycopg.Connection, psycopg.Connection], change: str) -> set[str]:
    old, new = pair
    new.execute(change)
    return set(check_upgrade.data_differences(old, new, lambda t, c: DEFAULTS.get((t, c))))


@pytest.mark.parametrize(
    "change",
    [
        "SELECT 1",
        "ALTER TABLE person ADD COLUMN age integer",
        "ALTER TABLE person ADD COLUMN colour text NOT NULL DEFAULT 'green'",
        "CREATE TABLE fresh (id integer); INSERT INTO fresh VALUES (1)",
        "ALTER TABLE person ADD COLUMN size integer GENERATED ALWAYS AS (length(name)) STORED",
    ],
)
def test_nothing_is_found_where_no_old_data_changed(pair, change: str) -> None:
    assert found(pair, change) == set()


@pytest.mark.parametrize(
    ("change", "line"),
    [
        ("DELETE FROM person WHERE name = 'Ada'", "person: rows lost"),
        # two equal rows of a table without a key count twice
        (
            "DELETE FROM line WHERE ctid = (SELECT min(ctid) FROM line)",
            "line: rows lost",
        ),
        ("DELETE FROM sample", "sample: rows lost"),
        ("DROP TABLE line", "line: table gone"),
        ("ALTER TABLE person DROP COLUMN note", "person.note: column gone"),
        ("UPDATE person SET note = '' WHERE note IS NULL", "person.note: values changed"),
        ("INSERT INTO person (name) VALUES ('Alan')", "person: rows added"),
        ("INSERT INTO line VALUES ('a')", "line: rows added"),
        (
            "ALTER TABLE person ADD COLUMN colour text",
            "person.colour: old rows do not have the default of the model",
        ),
        (
            "ALTER TABLE person ADD COLUMN colour text NOT NULL DEFAULT 'red'",
            "person.colour: old rows do not have the default of the model",
        ),
    ],
)
def test_every_kind_of_loss_or_change_is_found(pair, change: str, line: str) -> None:
    assert found(pair, change) == {line}


def test_a_default_that_the_database_holds_is_compared_as_its_value() -> None:
    assert check_upgrade.model_default()("agents_agent", "server_yes_date") == ""


def test_an_accepted_line_counts_once_and_an_old_one_fails() -> None:
    accepted = {"person: rows added", "gone: table gone"}
    new, stale = check_upgrade.judge({"person: rows added", "line: rows lost"}, accepted)
    assert new == ["line: rows lost"]
    assert stale == ["gone: table gone"]


def test_a_table_the_runtime_role_cannot_use_is_found(pair) -> None:
    _, new = pair
    new.execute("GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA public TO shiso_app")
    assert check_upgrade.tables_without_rights(new) == []
    new.execute("REVOKE INSERT ON person FROM shiso_app")
    assert check_upgrade.tables_without_rights(new) == ["person"]


def test_the_partitions_of_one_database_are_made_in_the_other(pair) -> None:
    function = (
        "CREATE FUNCTION shiso_prune_create_partition(parent text, day date) RETURNS void "
        "LANGUAGE plpgsql AS $f$ BEGIN EXECUTE format('CREATE TABLE %I PARTITION OF %I "
        "FOR VALUES FROM (%L) TO (%L)', parent || '_' || to_char(day, 'YYYYMMDD'), parent, day, "
        "day + 1); END $f$"
    )
    old, new = pair
    for connection in (old, new):
        connection.execute(function)
    old.execute("SELECT shiso_prune_create_partition('sample', '2026-02-01')")
    new.execute("SELECT shiso_prune_create_partition('sample', '2026-03-01')")
    check_upgrade.same_partitions(old, new)
    for connection in (old, new):
        assert check_upgrade.partitions(connection) == {
            ("sample", "2026-02-01"),
            ("sample", "2026-03-01"),
        }


def test_ci_has_a_job_that_runs_the_script() -> None:
    import yaml

    jobs = yaml.safe_load(
        (SCRIPT.parents[1] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )["jobs"]
    runs = [step.get("run", "") for step in jobs["upgrade"]["steps"]]
    assert any("python scripts/check_upgrade.py" in run for run in runs)
    assert "upgrade" in jobs["ci-passed"]["needs"]
