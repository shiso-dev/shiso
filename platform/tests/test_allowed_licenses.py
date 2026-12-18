"""The three licence gates (Python, npm, Go) read one allowed-licence list (decision 0162)."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _accepts(name: str, module: ModuleType, spdx_id: str) -> bool:
    if name == "check_licenses":
        return bool(module.license_ok(spdx_id))
    if name == "check_npm_licenses":
        return bool(module.license_ok(spdx_id))
    lock = {"Path": "x.example/m"}  # Go: a third-party module whose detected licence is spdx_id
    return bool(module.check([lock], "| x.example/m | v1 | any |", lambda _m: [spdx_id]) == [])


@pytest.fixture
def gates(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    names = ("check_licenses", "check_npm_licenses", "check_go_licenses")
    modules = {name: _load(name) for name in names}
    return sys.modules["allowed_licenses"], modules  # the one shared list, as the gates imported it


def test_a_licence_added_to_the_shared_list_is_accepted_by_all_three(gates, monkeypatch):
    shared, modules = gates
    assert not any(_accepts(n, m, "Test-Only-1.0") for n, m in modules.items())
    monkeypatch.setattr(shared, "ALLOWED_SPDX", shared.ALLOWED_SPDX | {"Test-Only-1.0"})
    assert all(_accepts(n, m, "Test-Only-1.0") for n, m in modules.items())


def test_a_licence_removed_from_the_shared_list_is_rejected_by_all_three(gates, monkeypatch):
    shared, modules = gates
    assert all(_accepts(n, m, "MIT") for n, m in modules.items())
    monkeypatch.setattr(shared, "ALLOWED_SPDX", shared.ALLOWED_SPDX - {"MIT"})
    assert not any(_accepts(n, m, "MIT") for n, m in modules.items())
