"""Settings for pytest: the real settings, but the database connects as shiso_migrate.

pytest-django creates and migrates the test database, which needs CREATEDB and DDL; the runtime
role (shiso_app, from SHISO_DB_PASSWORD) has neither. The role tests reach shiso_app explicitly.
"""

import os
import socket
import tempfile
from contextlib import suppress
from pathlib import Path

from shiso.settings import *  # noqa: F403
from shiso.settings import DATABASES

# One connection in the test process: a second one would not see an uncommitted test's rows.
# The role tests run `manage.py` with the real settings.
DATABASES.pop("prune", None)
# By its number: tests answer name lookups themselves (`socket.getaddrinfo`), and psycopg looks the
# database's name up that way for every new connection, also the ones the pool opens when it grows.
# A pool that failed once waits twice as long before each new try, so later tests get none.
with suppress(OSError):  # a run that needs no database may name one that is not there
    DATABASES["default"]["HOST"] = socket.gethostbyname(str(DATABASES["default"]["HOST"]))
# Moved aside, so a test's `manage.py` subprocess holds the prune role only when the test says so.
if _PRUNE := os.environ.pop("SHISO_PRUNE_DB_PASSWORD", ""):
    os.environ["SHISO_TEST_PRUNE_DB_PASSWORD"] = _PRUNE
DATABASES["default"]["USER"] = "shiso_migrate"
DATABASES["default"]["PASSWORD"] = os.environ["SHISO_MIGRATE_DB_PASSWORD"]

PASSWORD_HASHERS = ["tests.hashers.OneRound"]  # same algorithm, so `manage.py` reads them too

MEDIA_ROOT = str(Path(tempfile.gettempdir()) / "shiso-test-filestore")

SHISO_TEST_ACTIONS = (
    True  # registers `noop.echo` and `agent.noop_marker` (fleet.operations.actions)
)
