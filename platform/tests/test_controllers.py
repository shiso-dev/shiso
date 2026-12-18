"""Controllers per module and the loader that turns them into URL patterns (MOD1 part 3).

Small modules in tmp_path with plain controller classes. Each test gets module names no other
test uses, so Python's import cache never carries one test's classes into the next.
"""

import itertools
import logging
import sys
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import RequestFactory

from shiso.modules import ModuleError, load_modules

SERIES = "0.0"
_ids = itertools.count()


@pytest.fixture
def world(tmp_path: Path):
    """world(core={name: (depends, source)}, addons={...}) -> URL patterns.

    A `<P>` in a source stands for the unique module-name prefix of that call."""
    made: list[str] = []
    paths = [str(tmp_path / "core"), str(tmp_path / "addons")]

    def write(root: Path, prefix: str, name: str, depends: list[str], source: str) -> None:
        folder = root / f"{prefix}{name}"
        (folder / "controllers").mkdir(parents=True)
        for d in (folder, folder / "controllers"):
            (d / "__init__.py").write_text("")
        (folder / "apps.py").write_text("")
        manifest = {
            "name": f"{prefix}{name}",
            "version": "0.0.1.0.0",
            "summary": name,
            "author": "x",
            "license": "AGPL-3.0-only",
            "depends": [f"{prefix}{d}" for d in depends],
            "contract": 1,
        }
        (folder / "__manifest__.py").write_text(repr(manifest))
        (folder / "controllers" / "main.py").write_text(source.replace("<P>", prefix))
        made.append(f"{prefix}{name}")

    def build(core: dict[str, Any], addons: dict[str, Any] | None = None) -> list[Any]:
        from shiso.controllers import build_patterns

        prefix = f"c{next(_ids)}_"
        core_dir, addon_dir = tmp_path / "core", tmp_path / "addons"
        core_dir.mkdir(exist_ok=True)
        addon_dir.mkdir(exist_ok=True)
        for root, specs in ((core_dir, core), (addon_dir, addons or {})):
            for name, (depends, source) in specs.items():
                write(root, prefix, name, depends, source)
        sys.path[:0] = paths
        modules = load_modules(core_dir, [addon_dir], SERIES)
        return build_patterns(modules, core_dir)

    yield build
    for key in [k for k in sys.modules if any(k == m or k.startswith(m + ".") for m in made)]:
        del sys.modules[key]
    sys.path[:] = [p for p in sys.path if p not in paths]


HEAD = "from base.http import Controller, route\n"
BASE = HEAD + (
    "class Hello(Controller):\n"
    "    @route('hello', name='hello')\n"
    "    def hello(self, request):\n"
    "        return 'a'\n"
    "    @route('bye', name='bye')\n"
    "    def bye(self, request):\n"
    "        return 'a-bye'\n"
)
OTHER = HEAD + (
    "class Other(Controller):\n"
    "    @route('hello', name='x')\n"
    "    def go(self, request):\n"
    "        return 'x'\n"
)
AGENT = HEAD + (
    "class Agent(Controller):\n"
    "    @route('agent/v1/x', name='x')\n"
    "    def go(self, request):\n"
    "        return 'x'\n"
)


def sub(parent: str, text: str, name: str = "Sub") -> str:
    return (
        HEAD
        + f"from <P>{parent}.controllers.main import Hello\n"
        + f"class {name}(Hello):\n"
        + "    @route('hello', name='hello')\n"
        + f"    def hello(self, request):\n        return '{text}'\n"
    )


def by_name(patterns: list[Any]) -> dict[str, Any]:
    return {p.name: p for p in patterns}


def test_every_modules_controllers_are_collected(world):
    more = HEAD + (
        "class More(Controller):\n"
        "    @route('more/<int:pk>', name='more')\n"
        "    def go(self, request, pk):\n"
        "        return pk\n"
    )
    patterns = world({"a": ([], BASE), "b": (["a"], more)})
    assert sorted(p.name for p in patterns) == ["bye", "hello", "more"]
    assert str(by_name(patterns)["more"].pattern) == "more/<int:pk>"
    assert by_name(patterns)["hello"].callback(None) == "a"


def test_a_subclass_in_a_dependent_module_replaces_routes_and_keeps_the_rest(world):
    patterns = world({"a": ([], BASE), "b": (["a"], sub("a", "b"))})
    found = by_name(patterns)
    assert found["hello"].callback(None) == "b"
    assert found["bye"].callback(None) == "a-bye"  # not overridden, still served
    assert len(patterns) == 2  # the parent class is not served a second time


def test_overrides_chain_in_dependency_order(world):
    patterns = world({"a": ([], BASE), "b": (["a"], sub("a", "b")), "c": (["b"], sub("b", "c"))})
    assert by_name(patterns)["hello"].callback(None) == "c"
    assert by_name(patterns)["bye"].callback(None) == "a-bye"


def test_a_dependent_sibling_wins_whatever_the_discovery_order(world):
    # Folders are found in name order: b, c. `b` depends on `c`, so dependency order is c, b.
    patterns = world({"a": ([], BASE), "c": (["a"], sub("a", "c")), "b": (["c"], sub("a", "b"))})
    assert by_name(patterns)["hello"].callback(None) == "b"


def test_two_modules_overriding_the_same_controller_are_chained_with_a_warning(world, caplog):
    with caplog.at_level(logging.WARNING, logger="shiso.modules"):
        patterns = world(
            {"a": ([], BASE)},
            {"b": (["a"], chained("a", "hello", "b")), "c": (["a"], chained("a", "hello", "c"))},
        )
    assert by_name(patterns)["hello"].callback(None) == "a+b+c"  # c, the later name, runs first
    warnings = [r.getMessage() for r in caplog.records if r.name == "shiso.modules"]
    assert len(warnings) == 1
    assert "_b" in warnings[0] and "_c" in warnings[0] and "'hello'" in warnings[0]


def test_the_chain_order_does_not_depend_on_folder_discovery_order(world):
    # Core folders are found before add-on folders: a, z, then b. By name b sorts before z, so
    # z runs first and its marker is added last, whatever the discovery order.
    patterns = world(
        {"a": ([], BASE), "z": (["a"], chained("a", "hello", "z"))},
        {"b": (["a"], chained("a", "hello", "b"))},
    )
    assert by_name(patterns)["hello"].callback(None) == "a+b+z"


def test_a_route_override_with_no_arguments_inherits_the_parents_route(world):
    parent = HEAD + (
        "class Hello(Controller):\n"
        "    @route('hello/<str:t>', name='hello', methods=('GET',), kwargs={'k': 'v'})\n"
        "    def hello(self, request, t, k):\n"
        "        return 'a' + t + k\n"
    )
    child = (
        HEAD
        + "from <P>a.controllers.main import Hello\n"
        + "class Sub(Hello):\n"
        + "    @route()\n"
        + "    def hello(self, request, t, k):\n"
        + "        return super().hello(request, t, k) + '+b'\n"
    )
    found = by_name(world({"a": ([], parent)}, {"b": (["a"], child)}))
    hello = found["hello"]
    assert str(hello.pattern) == "hello/<str:t>"
    assert hello.default_args == {"k": "v"}
    assert hello.callback(RequestFactory().get("/"), t="1", k="v") == "a1v+b"
    assert hello.callback(RequestFactory().post("/"), t="1", k="v").status_code == 405


def test_a_route_with_no_arguments_needs_a_parent_route_of_that_name():
    from base.http import Controller, route

    with pytest.raises(ImproperlyConfigured, match=r"Lonely.*hello"):

        class Lonely(Controller):
            @route()
            def hello(self, request):
                return "x"


def test_the_same_route_path_in_unrelated_modules_is_refused(world):
    with pytest.raises(ModuleError) as err:
        world({"a": ([], BASE), "b": ([], OTHER)})
    text = str(err.value)
    assert "_a" in text and "_b" in text and "'hello'" in text


def test_the_same_route_path_is_fine_when_one_module_depends_on_the_other(world):
    patterns = world({"a": ([], BASE), "b": (["a"], OTHER)})
    assert [p.callback(None) for p in patterns if str(p.pattern) == "hello"] == ["x"]  # b wins


def test_core_may_declare_agent_routes(world):
    assert [p.name for p in world({"a": ([], AGENT)})] == ["x"]


def test_an_add_on_may_not_declare_agent_routes(world):
    with pytest.raises(ModuleError) as err:
        world({"a": ([], BASE)}, {"x": (["a"], AGENT)})
    assert "agent/v1/x" in str(err.value) and "_x" in str(err.value)


def test_route_options_methods_kwargs_regex_and_ready_made_views(world):
    source = HEAD + (
        "from django.http import HttpResponse\n"
        "class Odd(Controller):\n"
        "    @route('only-get', name='g', methods=('GET',))\n"
        "    def g(self, request):\n        return HttpResponse('ok')\n"
        "    @route('k/<str:t>', name='k', kwargs={'purpose': 'p'})\n"
        "    def k(self, request, t, purpose):\n        return purpose + t\n"
        "    rx = route(r'^zz/', name='rx', regex=True, view=lambda request: 'rx')\n"
    )
    found = by_name(world({"a": ([], source)}))
    assert found["g"].callback(RequestFactory().get("/")).status_code == 200
    assert found["g"].callback(RequestFactory().post("/")).status_code == 405
    assert found["k"].callback(None, t="1", **found["k"].default_args) == "p1"
    assert type(found["rx"].pattern).__name__ == "RegexPattern"
    assert found["rx"].callback(None) == "rx"


def chained(parent: str, attr: str, tag: str) -> str:
    """A subclass of `parent`'s Hello that overrides route `attr` and appends `tag` to super's."""
    path = {"hello": "hello", "bye": "bye"}[attr]
    return (
        HEAD
        + f"from <P>{parent}.controllers.main import Hello\n"
        + f"class {tag.upper()}(Hello):\n"
        + f"    @route('{path}', name='{attr}')\n"
        + f"    def {attr}(self, request):\n        return super().{attr}(request) + '+{tag}'\n"
    )


def test_unrelated_modules_extending_one_controller_with_different_routes_combine(world):
    adds = HEAD + (
        "from <P>a.controllers.main import Hello\n"
        "class Adds(Hello):\n"
        "    @route('new', name='new')\n"
        "    def new(self, request):\n        return 'new'\n"
    )
    patterns = world(
        {"a": ([], BASE)}, {"b": (["a"], chained("a", "hello", "b")), "c": (["a"], adds)}
    )
    found = by_name(patterns)
    assert found["hello"].callback(None) == "a+b"  # the override still runs, over core's
    assert found["new"].callback(None) == "new"
    assert found["bye"].callback(None) == "a-bye"
    assert len(patterns) == 3


def test_combined_overrides_of_different_routes_all_run_through_super(world):
    patterns = world(
        {"a": ([], BASE)},
        {"b": (["a"], chained("a", "hello", "b")), "c": (["a"], chained("a", "bye", "c"))},
    )
    found = by_name(patterns)
    assert found["hello"].callback(None) == "a+b"
    assert found["bye"].callback(None) == "a-bye+c"


def test_a_dependent_sibling_wins_a_shared_route_and_keeps_the_others_new_route(world):
    # `b` depends on `c`; both extend Hello. `c` also adds a route, which must not be dropped.
    c_source = sub("a", "c") + (
        "    @route('extra', name='extra')\n    def extra(self, request):\n        return 'extra'\n"
    )
    patterns = world({"a": ([], BASE), "c": (["a"], c_source), "b": (["c"], sub("a", "b"))})
    found = by_name(patterns)
    assert found["hello"].callback(None) == "b"
    assert found["extra"].callback(None) == "extra"


SKIPS_SESSION = {
    "sets it itself": (
        "from rest_framework.views import APIView\n"
        "class V(APIView):\n    no_session = True\n"
        "class Open(Controller):\n    rx = route('open/x', name='x', view=V.as_view())\n"
    ),
    "inherits it from AgentView": (
        "from fleet.controllers.agent_views import AgentView\n"
        "class V(AgentView):\n    pass\n"
        "class Open(Controller):\n    rx = route('open/x', name='x', view=V.as_view())\n"
    ),
}


@pytest.mark.parametrize("source", SKIPS_SESSION.values(), ids=SKIPS_SESSION.keys())
def test_an_add_on_may_not_declare_a_route_that_skips_the_session_checks(world, source):
    """Decision 0186: the no-session routes are a closed set in core, also outside agent/."""
    with pytest.raises(ModuleError) as err:
        world({"a": ([], BASE)}, {"x": (["a"], HEAD + source)})
    assert "open/x" in str(err.value) and "_x" in str(err.value)
