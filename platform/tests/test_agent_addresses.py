"""The addresses of the agents (`/agent/`) belong to core: an add-on's route answers every other
address it fits and none of these, however its pattern is spelled."""

import itertools
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from django.conf import settings as project
from django.test import Client
from django.urls import reverse

from shiso.controllers import build_patterns
from shiso.modules import Module, ModuleError

_ids = itertools.count()
AGENT_ADDRESSES = ["/agent/v1/x", "/agent/v2/x", "/agent/"]
# how it is spelled -> (the route's arguments, an address it answers)
SPELLINGS = {
    "a group": ("r'^(?:agent|other)/v1/x', regex=True", "/other/v1/x"),
    "upper case": ("r'(?i)^AGENT/v1/x', regex=True", "/AGENT/v1/x"),
    "a parameter": ("'<str:a>/v1/x'", "/other/v1/x"),
    "the whole path": ("'<path:p>'", "/other/v1/x"),
}
EVERY_MODULE = {m.name for m in project.SHISO_MODULES}


@pytest.fixture
def add_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Any):
    """add_on(route arguments, core module names) -> its module name; the site then serves the
    routes of these core modules and of the add-on, with nothing in front of them."""
    monkeypatch.syspath_prepend(str(tmp_path))

    def make(arguments: str, core: set[str]) -> str:
        name = f"agent_address_{next(_ids)}"
        folder = tmp_path / name / "controllers"
        folder.mkdir(parents=True)
        (tmp_path / name / "__init__.py").write_text("")
        (folder / "__init__.py").write_text("")
        (folder / "main.py").write_text(
            "from django.http import HttpResponse\n"
            "from base.http import Controller, route\n"
            "class Mine(Controller):\n"
            f"    @route({arguments}, name='{name}')\n"
            "    def go(self, request, **kwargs):\n"
            "        return HttpResponse('add-on')\n"
        )
        module = Module(name, tmp_path / name, {"depends": ["base"]}, (name,))
        loaded = [m for m in project.SHISO_MODULES if m.name in core]
        urls = ModuleType(f"{name}_urls")
        urls.urlpatterns = build_patterns([*loaded, module], project.BASE_DIR)  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, urls.__name__, urls)
        settings.ROOT_URLCONF, settings.MIDDLEWARE = urls.__name__, []
        return name

    yield make
    for key in [k for k in sys.modules if k.startswith("agent_address_")]:
        del sys.modules[key]


@pytest.mark.parametrize("core", [{"base"}, EVERY_MODULE], ids=["only base", "with fleet"])
@pytest.mark.parametrize("spelling", SPELLINGS)
def test_an_add_ons_route_answers_its_address_and_no_agent_address(add_on, spelling, core):
    arguments, address = SPELLINGS[spelling]
    add_on(arguments, core)
    assert Client().get(address).content == b"add-on"
    for agents in AGENT_ADDRESSES:
        # fleet answers its own /agent/v1/ first: 400, no agent headers in this request
        expected = 400 if "fleet" in core and agents == "/agent/v1/x" else 404
        answer = Client().get(agents)
        assert (answer.status_code, b"add-on" in answer.content) == (expected, False), agents


def test_reverse_gives_the_add_ons_address(add_on):
    one = add_on(SPELLINGS["a parameter"][0], {"base"})
    assert reverse(one, kwargs={"a": "other"}) == "/other/v1/x"
    whole = add_on(SPELLINGS["the whole path"][0], {"base"})
    assert reverse(whole, kwargs={"p": "other/v1/x"}) == "/other/v1/x"


@pytest.mark.parametrize("arguments", ["'agent/v1/x'", "r'^agent/v1/x', regex=True"])
def test_a_plain_agent_address_is_refused_at_the_start(add_on, arguments):
    with pytest.raises(ModuleError, match="may not declare agent route"):
        add_on(arguments, {"base"})
