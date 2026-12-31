"""The database side of the apply step: one run at a time, a backup first, a restore on failure.

`pg_dump` and `pg_restore` run as the schema owner (the role this process connects as). The
password goes to them in the environment, never on a command line.
"""

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from django.conf import settings
from django.db import connection, connections

from base.audit.redaction import scrub_error_text

LOCK_KEY = "SELECT pg_try_advisory_lock(hashtext('shiso.apply_modules'))"
UNFINISHED = "apply-unfinished"  # in the backup folder while a run has not ended
MIB = 1024 * 1024
# The line that creates schema `public` in a dump's table of contents; restore makes it itself.
CREATE_PUBLIC = re.compile(r"^\d+; \d+ \d+ SCHEMA - public ")


class ApplyRefused(Exception):
    """The run stopped before it changed anything."""


class RestoreFailed(Exception):
    """The database could not be put back. SHISO must stay down until someone does it by hand."""


def _database() -> dict[str, Any]:
    return dict(settings.DATABASES["default"])


def _libpq_env() -> dict[str, str]:
    db = _database()
    return {
        **os.environ,
        "PGHOST": str(db["HOST"]),
        "PGPORT": str(db["PORT"]),
        "PGUSER": str(db["USER"]),
        "PGPASSWORD": str(db["PASSWORD"]),
        "PGDATABASE": str(db["NAME"]),
    }


def _connect(**options: Any) -> psycopg.Connection[Any]:
    db = _database()
    return psycopg.connect(
        host=db["HOST"],
        port=db["PORT"],
        dbname=db["NAME"],
        user=db["USER"],
        password=db["PASSWORD"],
        **options,
    )


def backup_folder() -> Path:
    if not settings.SHISO_BACKUP_DIR:
        raise ApplyRefused("SHISO_BACKUP_DIR is not set: there is nowhere to put the backup")
    return Path(settings.SHISO_BACKUP_DIR)


@contextmanager
def apply_lock() -> Iterator[None]:
    """Hold the database lock for the whole run; a second run is refused, not queued."""
    with _connect(autocommit=True) as lock:
        row = lock.execute(
            "SELECT tableowner = current_user FROM pg_tables WHERE tablename = 'modules_module'"
        ).fetchone()
        if row is None or not row[0]:
            raise ApplyRefused(
                "Run as the role that owns the schema (scripts/apply_modules.sh does)"
            )
        got = lock.execute(LOCK_KEY).fetchone()
        if got is None or not got[0]:
            raise ApplyRefused("Another apply_modules is already running; try again when it ends")
        folder = backup_folder()
        if (folder / UNFINISHED).exists():
            raise ApplyRefused(
                f"An earlier run did not finish ({folder / UNFINISHED}). Restore the database "
                "from the backup named in that file, or remove the file if nothing is wrong"
            )
        yield


def take_backup() -> Path:
    """`pg_dump -Fc` into the backup folder, after checking the free space. Never pruned."""
    folder = backup_folder()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    free = shutil.disk_usage(folder).free
    if free < settings.SHISO_BACKUP_MIN_FREE_MB * MIB:
        raise ApplyRefused(
            f"Only {free // MIB} MB free in {folder}; SHISO_BACKUP_MIN_FREE_MB is "
            f"{settings.SHISO_BACKUP_MIN_FREE_MB}. Nothing was changed"
        )
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    dump = folder / f"shiso-{stamp}-apply.dump"
    done = subprocess.run(
        ["pg_dump", "--format=custom", "--file", str(dump)],
        env=_libpq_env(),
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        dump.unlink(missing_ok=True)
        why = scrub_error_text(done.stderr.strip())
        raise ApplyRefused(f"pg_dump failed, nothing was changed: {why}")
    (folder / UNFINISHED).write_text(str(dump), encoding="utf-8")
    return dump


def finish_run() -> None:
    (backup_folder() / UNFINISHED).unlink(missing_ok=True)


def restore_command(dump: Path) -> str:
    return f"pg_restore --clean --if-exists --no-owner --dbname {_database()['NAME']} {dump}"


def restore_backup(dump: Path) -> None:
    """Replace the whole `public` schema with the dump's: whatever the failed run created (the
    add-on's tables) goes too, which `pg_restore --clean` alone would leave behind."""
    connections.close_all()
    try:
        with _connect(autocommit=True) as db:
            db.execute("DROP SCHEMA public CASCADE")
            db.execute("CREATE SCHEMA public")
        env = _libpq_env()
        listing = subprocess.run(
            ["pg_restore", "--list", str(dump)], env=env, capture_output=True, text=True, check=True
        ).stdout.splitlines()
        with tempfile.TemporaryDirectory() as scratch:
            use = Path(scratch) / "restore.list"
            use.write_text("\n".join(x for x in listing if not CREATE_PUBLIC.match(x)) + "\n")
            subprocess.run(
                [
                    "pg_restore",
                    "--exit-on-error",
                    "--no-owner",
                    "--use-list",
                    str(use),
                    "--dbname",
                    str(_database()["NAME"]),
                    str(dump),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
    except (psycopg.Error, subprocess.CalledProcessError, OSError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        raise RestoreFailed(
            f"The database could not be restored ({scrub_error_text(detail.strip())}). "
            "Keep SHISO down. "
            f"The backup is {dump}; by hand: {restore_command(dump)}"
        ) from exc
    connection.close()
