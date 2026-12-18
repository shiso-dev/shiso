"""Test settings that also load the add-on template (`docs/modules/template`) as `my_addon`.

The template folder is not named as its module, so it is copied to a temporary folder first.
Not the default: a loaded module changes INSTALLED_APPS and the views for every test.
Run: pytest --ds=tests.template_addon_settings base/tests/test_template_addon.py
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

_addons = Path(tempfile.mkdtemp(prefix="shiso_template_addons_"))
atexit.register(shutil.rmtree, _addons, ignore_errors=True)
shutil.copytree(
    Path(__file__).resolve().parents[2] / "docs" / "modules" / "template",
    _addons / "my_addon",
    ignore=shutil.ignore_patterns("__pycache__"),
)
os.environ["SHISO_ADDONS_PATH"] = str(_addons)
os.environ["SHISO_LOAD_ADDONS"] = "all"  # no module row for it in the dev database

from tests.settings import *  # noqa: E402, F403
