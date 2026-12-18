"""Settings for pytest: the real settings, but the database connects as shiso_migrate.

pytest-django creates and migrates the test database, which needs CREATEDB and DDL; the runtime
role (shiso_app, from SHISO_DB_PASSWORD) has neither. The role tests reach shiso_app explicitly.
"""

import os

from shiso.settings import *  # noqa: F403
from shiso.settings import DATABASES

DATABASES["default"]["USER"] = "shiso_migrate"
DATABASES["default"]["PASSWORD"] = os.environ["SHISO_MIGRATE_DB_PASSWORD"]

SHISO_TEST_ACTIONS = (
    True  # registers `noop.echo` and `agent.noop_marker` (fleet.operations.actions)
)
