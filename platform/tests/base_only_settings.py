"""Test settings that load only `base`, as a new SHISO without any other module does.

Not the default: every other module's tables, routes and views are missing. Use a database name of
its own, because the test database has fewer tables.
Run: pytest --ds=tests.base_only_settings base/tests/test_base_alone.py
"""

import os

os.environ["SHISO_LOAD_ADDONS"] = "none"

from tests.settings import *  # noqa: E402, F403
