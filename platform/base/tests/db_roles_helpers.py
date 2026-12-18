"""Helpers moved out of test_db_roles.py (MOD1 part 4b)."""

import os
import subprocess
import sys
from collections.abc import Iterator

import psycopg
import pytest

from .environment import PLATFORM_DIR


def _connect(user: str, password: str, dbname: str | None = None) -> psycopg.Connection:
    return psycopg.connect(
        host=os.environ["SHISO_DB_HOST"],
        port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname=dbname or os.environ["SHISO_DB_NAME"],
        user=user,
        password=password,
        connect_timeout=5,
        autocommit=True,
    )


@pytest.fixture
def migrate_conn() -> Iterator[psycopg.Connection]:
    with _connect("shiso_migrate", os.environ["SHISO_MIGRATE_DB_PASSWORD"]) as conn:
        yield conn


def _manage(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "django", *args],
        cwd=PLATFORM_DIR,
        env={**os.environ, "DJANGO_SETTINGS_MODULE": "shiso.settings", **env},
        capture_output=True,
        text=True,
        timeout=120,
    )
