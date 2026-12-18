"""Test settings that also load the `signin_example` add-on, through SHISO_ADDONS_PATH.

Not the default: a loaded module changes INSTALLED_APPS and the sign-in page for every test.
Run: pytest --ds=tests.signin_settings base/tests/test_signin_addon.py (and the sign-in tests).
"""

import os
from pathlib import Path

os.environ["SHISO_ADDONS_PATH"] = str(Path(__file__).resolve().parent / "addons")
os.environ["SHISO_LOAD_ADDONS"] = "all"  # no module row for it in the dev database

from tests.settings import *  # noqa: E402, F403
