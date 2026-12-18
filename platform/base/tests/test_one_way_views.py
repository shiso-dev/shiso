"""Decision 0162: XML views with `inherit_id` and `xpath` are the one way to declare and extend a
screen. The Python route (`views_ui.py`, `views_ext.py`, the `Extension` class) stays gone."""

import importlib
from pathlib import Path

import pytest

from base.view_engine import declarations

PLATFORM = Path(__file__).resolve().parents[2]


def test_no_module_ships_a_python_view_declaration():
    found = [
        str(path.relative_to(PLATFORM))
        for name in ("views_ui.py", "views_ext.py")
        for path in PLATFORM.rglob(name)
        if ".venv" not in path.parts and "node_modules" not in path.parts
    ]
    assert not found, f"declare and extend screens in XML views, not in {found}"


def test_the_python_extension_mechanism_is_gone():
    assert not hasattr(declarations, "Extension")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("base.view_engine.extensions")
