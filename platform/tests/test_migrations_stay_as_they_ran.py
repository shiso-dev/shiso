"""A migration that ran is history: it reads no number from today's code, so a new installation and
an old one hold the same database rules."""

import hashlib
import re
from importlib import import_module
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RULES = {  # migration -> sha256 of the SQL that ran, forward and backward
    "base.audit.migrations.0005_keep_rules": (
        "cb99e31813de01b79916103b6040a7e5540b2eb7fe20cd8a8f5784e8c4925b2b",
        "5fe324d2be14ba569ec27d715f4c8b2c4f543b63737333516ec639b31abd02fa",
    ),
    "fleet.operations.migrations.0010_keep_rules": (
        "d2555c336aec835fd9d52efbd5a6bcd482cf2afc61aced7c7ebeaca8ecfe05c0",
        "0ebb935cc1789ba103603bbd892c2004e4e1ba909abe14b63570089f7939fbc8",
    ),
    "discovery.migrations.0008_keep_rules": (
        "ce740a92a5136ca224d484314363163eb903157bc01c1e85ca60f4d215c44361",
        "83303fc904d62542f7e4751f5c2d490cd9e2313c854571788f6d9ef1c175b715",
    ),
}


def test_no_migration_reads_the_keep_period_from_the_code():
    readers = [
        str(path.relative_to(ROOT))
        for path in ROOT.glob("**/migrations/*.py")
        if re.search(r"\bbase\.retention\b", path.read_text("utf-8"))
    ]
    assert readers == []


@pytest.mark.parametrize("name", RULES)
def test_the_keep_rules_are_the_sql_that_ran(name):
    (operation,) = import_module(name).Migration.operations
    found = tuple(
        hashlib.sha256(sql.encode()).hexdigest() for sql in (operation.sql, operation.reverse_sql)
    )
    assert found == RULES[name]
